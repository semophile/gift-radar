"""Read-only Kurigram transport. No login, purchasing, listing, or session persistence."""

import asyncio
import hashlib
import hmac
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import structlog

from app.adapters.base import MarketAdapter, SourceUnavailable
from app.config import Settings
from app.domain import (
    Attribute,
    Collection,
    GiftIdentity,
    ListingBatch,
    ListingObservation,
    OwnerGiftObservation,
    ProviderGiftValue,
    ProviderReportedLastSale,
    VerifiedValueTarget,
    utcnow,
)


class TelegramAdapter(MarketAdapter):
    source = "telegram"

    def __init__(self, settings: Settings, client: Any = None):
        self.settings = settings
        self._client = client
        self._connected = False
        self._lock = asyncio.Lock()
        self._retry_after = 0.0

    @property
    def cooldown_remaining_seconds(self) -> float:
        return max(0.0, self._retry_after - time.monotonic())

    async def _connect(self):
        if not self.settings.telegram_configured:
            raise SourceUnavailable("Telegram collector disabled or credentials missing")
        if self._connected:
            return
        if self._client is None:
            from pyrogram import Client

            assert self.settings.telegram_api_hash is not None
            assert self.settings.telegram_session_string is not None
            self._client = Client(
                "gift-radar-readonly",
                api_id=self.settings.telegram_api_id,
                api_hash=self.settings.telegram_api_hash.get_secret_value(),
                session_string=self.settings.telegram_session_string.get_secret_value(),
                in_memory=True,
                no_updates=True,
                sleep_threshold=0,
            )
        try:
            authorized = await asyncio.wait_for(
                self._client.connect(), self.settings.request_timeout_seconds
            )
            if not authorized:
                await self.close()
                raise SourceUnavailable("Telegram session unauthorized")
            self._connected = True
        except Exception:
            raise SourceUnavailable("Telegram connection unavailable") from None

    async def _call(self, query, *, before_invoke: Callable[[], Awaitable[None]] | None = None):
        from pyrogram.errors import FloodWait
        from pyrogram.raw.functions.payments import (
            GetResaleStarGifts,
            GetStarGifts,
            GetUniqueStarGift,
            GetUniqueStarGiftValueInfo,
        )

        if type(query) not in {
            GetResaleStarGifts,
            GetStarGifts,
            GetUniqueStarGift,
            GetUniqueStarGiftValueInfo,
        }:
            raise SourceUnavailable("Telegram method outside read-only allowlist")
        async with self._lock:
            if time.monotonic() < self._retry_after:
                raise SourceUnavailable("Telegram rate-limit cooldown")
            await self._connect()
            for attempt in range(self.settings.max_retries + 1):
                # A durable watcher budget reserves every actual RPC, including retries.
                # Local budget/storage errors must not disconnect the shared client.
                await asyncio.sleep(self.settings.request_interval_seconds)
                if before_invoke is not None:
                    await before_invoke()
                try:
                    return await asyncio.wait_for(
                        self._client.invoke(
                            query,
                            # Kurigram 2.2.26 counts attempts, so zero sends no RPC.
                            # Retries remain bounded by this adapter's outer loop.
                            retries=1,
                            retry_delay=0,
                            sleep_threshold=0,
                            timeout=self.settings.request_timeout_seconds,
                        ),
                        self.settings.request_timeout_seconds,
                    )
                except FloodWait as exc:
                    if not isinstance(exc.value, (int, str)):
                        raise SourceUnavailable("Telegram rate limited") from None
                    try:
                        delay = max(0, int(exc.value))
                    except ValueError:
                        raise SourceUnavailable("Telegram rate limited") from None
                    self._retry_after = time.monotonic() + delay
                    if attempt == self.settings.max_retries or (
                        delay > self.settings.request_timeout_seconds
                    ):
                        raise SourceUnavailable("Telegram rate limited") from None
                    await asyncio.sleep(delay)
                except (TimeoutError, OSError):
                    if attempt == self.settings.max_retries:
                        raise SourceUnavailable(
                            "Telegram request timed out or disconnected"
                        ) from None
                    await asyncio.sleep(min(2**attempt, self.settings.request_timeout_seconds))
                except Exception:
                    await self.close()
                    raise SourceUnavailable("Telegram request unavailable") from None
        raise SourceUnavailable("Telegram request unavailable")

    async def get_collections(self) -> list[Collection]:
        from pyrogram.raw.functions.payments import GetStarGifts

        result = await self._call(GetStarGifts(hash=0))
        try:
            return [Collection(id=str(g.id), name=g.title or str(g.id)) for g in result.gifts]
        except Exception:
            raise SourceUnavailable("Malformed Telegram collections response") from None

    @staticmethod
    def _listings(gift, collection_id: str) -> list[ListingObservation]:
        from pyrogram.raw import types

        if not isinstance(gift, types.StarGiftUnique) or str(gift.gift_id) != collection_id:
            raise ValueError("Unexpected gift scope")
        attrs = []
        kind: Literal["model", "backdrop", "symbol"]
        for attr in gift.attributes:
            if isinstance(attr, types.StarGiftAttributeModel):
                kind, source_id = "model", str(attr.document.id)
            elif isinstance(attr, types.StarGiftAttributePattern):
                kind, source_id = "symbol", str(attr.document.id)
            elif isinstance(attr, types.StarGiftAttributeBackdrop):
                kind, source_id = "backdrop", str(attr.backdrop_id)
            else:
                continue
            attrs.append(
                Attribute(
                    kind=kind,
                    source_id=source_id,
                    name=attr.name,
                    rarity_permille=getattr(attr.rarity, "permille", None),
                )
            )
        identity = GiftIdentity(
            source="telegram",
            source_gift_id=str(gift.id),
            gift_id=str(gift.id),
            telegram_slug=gift.slug,
            collection_id=collection_id,
            collection=gift.title,
            number=gift.num,
            collection_verified=True,
        )
        observations = []
        seen = set()
        currency: Literal["TON", "XTR"]
        for amount in gift.resell_amount or []:
            if isinstance(amount, types.StarsTonAmount):
                currency, raw = "TON", Decimal(amount.amount)
                price = raw / Decimal(10**9)
            elif isinstance(amount, types.StarsAmount):
                if not -(10**9) < amount.nanos < 10**9:
                    raise ValueError("Invalid Stars nanos")
                currency = "XTR"
                raw = price = Decimal(amount.amount) + Decimal(amount.nanos) / Decimal(10**9)
            else:
                raise ValueError("Unknown currency")
            if currency in seen:
                raise ValueError("Duplicate currency")
            seen.add(currency)
            observations.append(
                ListingObservation(
                    identity=identity,
                    source_listing_id=f"{gift.id}:{currency}",
                    attributes=tuple(attrs),
                    currency=currency,
                    raw_price=raw,
                    price=price,
                    price_ton=price if currency == "TON" else None,
                    observed_at=utcnow(),
                    listing_url=f"https://t.me/nft/{gift.slug}",
                )
            )
        return observations

    async def get_listings(self, collection_id: str) -> ListingBatch:
        from pyrogram.raw.functions.payments import GetResaleStarGifts

        try:
            gift_id = int(collection_id)
            if gift_id <= 0 or str(gift_id) != collection_id:
                raise ValueError
        except ValueError:
            raise SourceUnavailable("Invalid Telegram collection ID") from None
        listings, seen_offsets, seen_listings = [], {""}, set()
        seen_gifts: set[int] = set()
        expected_count: int | None = None
        unstable = False
        offset, complete = "", False
        for _ in range(self.settings.max_pages):
            try:
                result = await self._call(
                    GetResaleStarGifts(
                        gift_id=gift_id,
                        offset=offset,
                        limit=self.settings.page_size,
                    )
                )
                if not isinstance(result.gifts, list):
                    raise ValueError
                if not isinstance(result.count, int) or result.count < 0:
                    raise ValueError
                if expected_count is not None and expected_count != result.count:
                    unstable = True
                expected_count = result.count
                for gift in result.gifts:
                    if gift.id in seen_gifts:
                        unstable = True
                    seen_gifts.add(gift.id)
                    for listing in self._listings(gift, collection_id):
                        if listing.source_listing_id not in seen_listings:
                            listings.append(listing)
                            seen_listings.add(listing.source_listing_id)
                next_offset = result.next_offset
                if next_offset is not None and not isinstance(next_offset, str):
                    raise ValueError
                if not next_offset:
                    complete = not unstable and len(seen_gifts) == expected_count
                    break
                if next_offset in seen_offsets:
                    break
                seen_offsets.add(next_offset)
                offset = next_offset
            except SourceUnavailable:
                if not listings:
                    raise
                break
            except Exception:
                break
        return ListingBatch(
            source=self.source,
            collection_id=collection_id,
            observed_at=utcnow(),
            listings=tuple(listings),
            complete=complete,
        )

    async def get_gift(self, slug: str):
        from pyrogram.raw.functions.payments import GetUniqueStarGift

        return await self._call(GetUniqueStarGift(slug=slug))

    @staticmethod
    def _value_info(result: Any, slug: str) -> ProviderGiftValue:
        """Raw TL contract ends here; URLs/user objects never enter persistence."""
        from pyrogram.raw.types.payments import UniqueStarGiftValueInfo

        def timestamp(value: Any, *, optional_zero: bool = False) -> datetime | None:
            if type(value) is not int or value < 0 or value > 2**31 - 1:
                raise ValueError("invalid_provider_timestamp")
            if value == 0:
                if optional_zero:
                    return None
                raise ValueError("invalid_provider_timestamp")
            return datetime.fromtimestamp(value, UTC)

        try:
            if not isinstance(result, UniqueStarGiftValueInfo):
                raise ValueError("invalid_provider_type")
            for flag in (result.last_sale_on_fragment, result.value_is_average):
                if flag is not None and type(flag) is not bool:
                    raise ValueError("invalid_provider_flag")
            if (result.last_sale_date is None) != (result.last_sale_price is None):
                raise ValueError("incomplete_reported_sale")
            if result.last_sale_on_fragment and result.last_sale_date is None:
                raise ValueError("contradictory_fragment_flag")
            sale = None
            if result.last_sale_date is not None:
                last_at = timestamp(result.last_sale_date)
                assert last_at is not None and result.last_sale_price is not None
                sale = ProviderReportedLastSale(
                    occurred_at=last_at,
                    price_minor=result.last_sale_price,
                    venue="fragment" if result.last_sale_on_fragment else "not_fragment",
                )
            fragment_url = None
            if isinstance(result.fragment_listed_url, str):
                link = urlsplit(result.fragment_listed_url)
                if (
                    link.scheme == "https"
                    and link.hostname == "fragment.com"
                    and (link.path == "/gifts" or link.path.startswith("/gifts/"))
                    and len(link.path) <= 480
                    and ".." not in link.path
                ):
                    # Retain a public catalogue link only; remove query/fragment/userinfo.
                    fragment_url = urlunsplit(("https", "fragment.com", link.path, "", ""))
            return ProviderGiftValue(
                telegram_slug=slug,
                observed_at=utcnow(),
                currency=result.currency,
                value_minor=result.value,
                value_is_average=bool(result.value_is_average),
                initial_sale_at=timestamp(result.initial_sale_date, optional_zero=True),
                initial_sale_stars=result.initial_sale_stars,
                initial_sale_price_minor=result.initial_sale_price,
                floor_price_minor=result.floor_price,
                average_price_minor=result.average_price,
                listed_count=result.listed_count,
                fragment_listed_count=result.fragment_listed_count,
                fragment_listed_url=fragment_url,
                last_sale=sale,
            )
        except Exception as exc:
            unavailable = SourceUnavailable("Malformed Telegram value info")
            unavailable.error_category = (
                "missing_required_field"
                if isinstance(exc, AttributeError)
                else "unsupported_shape"
                if str(exc) == "invalid_provider_type"
                else "malformed_payload"
            )
            raise unavailable from None

    async def get_value_info(
        self,
        slug: str,
        *,
        before_invoke: Callable[[], Awaitable[None]] | None = None,
    ) -> ProviderGiftValue:
        """Provider estimates/last-sale claims, never an executed trade feed."""
        from pyrogram.raw.functions.payments import GetUniqueStarGiftValueInfo

        result = await self._call(
            GetUniqueStarGiftValueInfo(slug=slug), before_invoke=before_invoke
        )
        return self._value_info(result, slug)

    def _owner_observation(self, result: Any, target: VerifiedValueTarget) -> OwnerGiftObservation:
        from pyrogram.raw import types

        stage = "identity"
        try:
            if not isinstance(result, types.payments.UniqueStarGift):
                raise ValueError("invalid_unique_gift_type")
            gift = result.gift
            if (
                not isinstance(gift, types.StarGiftUnique)
                or any(type(n) is not int or n <= 0 for n in (gift.id, gift.gift_id, gift.num))
                or str(gift.id) != target.telegram_gift_id
                or not isinstance(gift.slug, str)
                or gift.slug.lower() != target.telegram_slug.lower()
                or str(gift.gift_id) != target.collection_id
                or gift.num != target.number
            ):
                raise ValueError("unique_gift_identity_mismatch")
            stage = "owner"
            owner = None
            # No owner name, user vector, wallet or user ID leaves this adapter.
            if gift.owner_address is not None:
                if not isinstance(gift.owner_address, str) or len(gift.owner_address) > 256:
                    raise ValueError("invalid_public_owner")
                owner = "address:" + gift.owner_address
            elif isinstance(gift.owner_id, types.PeerUser):
                owner = "user:" + str(gift.owner_id.user_id)
            elif isinstance(gift.owner_id, types.PeerChannel):
                owner = "channel:" + str(gift.owner_id.channel_id)
            elif isinstance(gift.owner_id, types.PeerChat):
                owner = "chat:" + str(gift.owner_id.chat_id)
            fingerprint = None
            fingerprint_scope = None
            if owner is not None:
                if self.settings.telegram_session_string is None:
                    raise ValueError("owner_pseudonym_key_unavailable")
                # Stable across restart, rotates if the session credential is replaced.
                key = self.settings.telegram_session_string.get_secret_value().encode()
                fingerprint = hmac.new(
                    key, b"gift-radar-owner-v1:" + owner.encode(), hashlib.sha256
                ).hexdigest()
                fingerprint_scope = hmac.new(
                    key, b"gift-radar-owner-key-scope-v1", hashlib.sha256
                ).hexdigest()
            stage = "attributes"
            attrs = []
            kind: Literal["model", "symbol", "backdrop"]
            for item in gift.attributes:
                if isinstance(item, types.StarGiftAttributeModel):
                    kind, source_id = "model", str(item.document.id)
                elif isinstance(item, types.StarGiftAttributePattern):
                    kind, source_id = "symbol", str(item.document.id)
                elif isinstance(item, types.StarGiftAttributeBackdrop):
                    kind, source_id = "backdrop", str(item.backdrop_id)
                elif isinstance(item, types.StarGiftAttributeOriginalDetails):
                    # Known private provenance is intentionally not exported.
                    continue
                else:
                    raise ValueError("unknown_attribute_type")
                attrs.append(
                    Attribute(
                        kind=kind,
                        source_id=source_id,
                        name=item.name,
                        rarity_permille=getattr(item.rarity, "permille", None),
                    )
                )
            stage = "native_asks"
            asks = []
            currencies = set()
            for amount in gift.resell_amount or []:
                if isinstance(amount, types.StarsTonAmount):
                    if type(amount.amount) is not int:
                        raise ValueError("invalid_native_ask")
                    currency, price = "TON", Decimal(amount.amount) / 10**9
                    raw = Decimal(amount.amount)
                elif isinstance(amount, types.StarsAmount):
                    if type(amount.amount) is not int or type(amount.nanos) is not int:
                        raise ValueError("invalid_native_ask")
                    if not -(10**9) < amount.nanos < 10**9:
                        raise ValueError("invalid_stars_nanos")
                    currency = "XTR"
                    raw = price = Decimal(amount.amount) + Decimal(amount.nanos) / 10**9
                else:
                    raise ValueError("unknown_native_ask_currency")
                if not price.is_finite() or price < 0:
                    raise ValueError("invalid_native_ask")
                if currency in currencies:
                    raise ValueError("conflicting_native_ask_currency")
                currencies.add(currency)
                asks.append({"currency": currency, "raw_price": str(raw), "price": str(price)})
            stage = "canonical"
            return OwnerGiftObservation(
                gift_id=target.gift_id,
                telegram_slug=target.telegram_slug,
                telegram_gift_id=str(gift.id),
                collection_id=str(gift.gift_id),
                number=gift.num,
                observed_at=utcnow(),
                owner_fingerprint=fingerprint,
                attributes=tuple(attrs),
                native_asks=tuple(asks),
                owner_fingerprint_scope=fingerprint_scope,
                offers_possible=True if gift.offer_min_stars is not None else None,
                burned=bool(gift.burned),
            )
        except Exception as exc:
            # Fixed stage and exception type only; no response, owner or error body.
            structlog.get_logger().warning(
                "telegram_unique_gift_parse_unavailable", stage=stage, error_code=type(exc).__name__
            )
            unavailable = SourceUnavailable("Malformed Telegram unique gift evidence")
            unavailable.parse_stage = stage
            unavailable.error_category = (
                "missing_required_field"
                if isinstance(exc, AttributeError)
                else "unsupported_shape"
                if str(exc)
                in {
                    "invalid_unique_gift_type",
                    "unknown_native_ask_currency",
                    "unknown_attribute_type",
                }
                else "identity_unresolved"
                if str(exc) == "unique_gift_identity_mismatch"
                else "canonicalization_failure"
                if stage == "canonical"
                else "malformed_payload"
            )
            raise unavailable from None

    async def get_owner_observation(
        self,
        target: VerifiedValueTarget,
        *,
        before_invoke: Callable[[], Awaitable[None]] | None = None,
    ) -> OwnerGiftObservation:
        from pyrogram.raw.functions.payments import GetUniqueStarGift

        raw = await self._call(
            GetUniqueStarGift(slug=target.telegram_slug), before_invoke=before_invoke
        )
        return self._owner_observation(raw, target)

    async def healthcheck(self) -> str:
        if not self.settings.telegram_configured:
            return "disabled"
        try:
            await self.get_collections()
            return "ok"
        except SourceUnavailable:
            return "unavailable"

    async def close(self) -> None:
        if self._client is not None:
            try:
                await asyncio.wait_for(
                    self._client.disconnect(), self.settings.request_timeout_seconds
                )
            except Exception:
                pass
        self._connected = False
