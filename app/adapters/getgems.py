"""Verified-scope ordinary ReadApi listings; all scans remain partial."""

import math
import re
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Literal

import httpx

from app.adapters.base import Capabilities, SourceUnavailable
from app.adapters.getgems_read import ADDRESS, ReadApi
from app.adapters.listing_links import listing_link
from app.adapters.marketplace import ConfiguredMarket, amount, label_attribute, number
from app.config import MarketScope, Settings
from app.domain import GiftIdentity, ListingBatch, ListingObservation, utcnow

KINDS: dict[str, Literal["model", "backdrop", "symbol"]] = {
    "Model": "model",
    "Backdrop": "backdrop",
    "Symbol": "symbol",
}
SAFE_STATUSES = frozenset(
    {
        "AUTH_KEY_REQUIRED",
        "AUTH_REJECTED",
        "ACCESS_DENIED",
        "RATE_LIMITED",
        "HTTP_ERROR",
        "RESPONSE_TOO_LARGE",
        "INVALID_RESPONSE",
        "READ_UNAVAILABLE",
    }
)
SECRET_MARKERS = re.compile(
    r"(?i)(?:https?://|tgws\.|query_id=|auth_date=|user_auth|authorization|"
    r"initdata|cookie|bearer\s|api[_-]?key)",
)


def _text(value: object, maximum: int = 512) -> str | None:
    if (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and not any(ord(char) < 32 for char in value)
        and not SECRET_MARKERS.search(value)
    ):
        return value
    return None


def _address(value: object) -> str:
    if not isinstance(value, str) or not ADDRESS.fullmatch(value):
        raise ValueError("getgems_asset_address_invalid")
    return value


def _price(value: object) -> tuple[str, Decimal]:
    if type(value) is int:
        native = str(value)
    elif isinstance(value, str):
        native = value
    else:
        raise ValueError("getgems_price_nano_invalid")
    if not re.fullmatch(r"[1-9][0-9]{0,37}", native):
        raise ValueError("getgems_price_nano_invalid")
    with localcontext() as context:
        context.prec = 50
        price = amount(Decimal(native) / Decimal(1_000_000_000))
    return native, price


def _rarity(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("getgems_rarity_invalid")
    if isinstance(value, str) and len(value) > 64:
        raise ValueError("getgems_rarity_invalid")
    try:
        percent = Decimal(value)
    except InvalidOperation:
        raise ValueError("getgems_rarity_invalid") from None
    if not percent.is_finite() or not 0 <= percent <= 100:
        raise ValueError("getgems_rarity_invalid")
    with localcontext() as context:
        context.prec = 100
        rate = percent * 10
    # Canonical schema stores integral permille. Never round an exact source percent.
    return int(rate) if rate == int(rate) else None


def page(response: object, limit: int = 100) -> tuple[list[dict[str, Any]], str | None]:
    """Validate the provider envelope without changing raw rows or inventing coverage."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("getgems_page_limit_invalid")
    if not isinstance(response, dict) or response.get("success") is not True:
        raise ValueError("getgems_provider_response_invalid")
    result = response.get("response")
    if not isinstance(result, dict):
        raise ValueError("getgems_provider_response_invalid")
    rows = result.get("items")
    if (
        not isinstance(rows, list)
        or len(rows) > limit
        or any(not isinstance(row, dict) for row in rows)
    ):
        raise ValueError("getgems_provider_items_invalid")
    if "cursor" not in result:
        raise ValueError("getgems_provider_cursor_invalid")
    cursor = result["cursor"]
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 1024):
        raise ValueError("getgems_provider_cursor_invalid")
    return rows, cursor or None


def safe_item(row: object) -> dict[str, Any]:
    """Explicit asset/history/offer allowlist; no owner, wallet URL or credential data."""
    if not isinstance(row, dict):
        return {}
    result: dict[str, Any] = {}
    for key in ("address", "nftAddress", "collectionAddress", "offerAddress", "contractAddress"):
        value = row.get(key)
        if key in row and value is None:
            result[key] = None
        elif isinstance(value, str) and ADDRESS.fullmatch(value):
            result[key] = value
    for key in (
        "name",
        "kind",
        "currency",
        "type",
        "contractType",
        "version",
        "time",
        "lt",
        "hash",
    ):
        value = _text(row.get(key))
        if value is not None:
            result[key] = value
    for key in (
        "fullPrice",
        "profitPrice",
        "feePrice",
        "royaltyPrice",
        "marketplaceFee",
        "royaltyAmount",
        "price",
        "priceNano",
        "rarityPercent",
    ):
        value = row.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
        elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,80}(?:\.[0-9]{1,30})?", value):
            result[key] = value
        elif key in row and value is None:
            result[key] = None
    for key in ("timestamp", "finishAt", "index", "rarityRank", "maxShapeCount"):
        value = row.get(key)
        if type(value) is int and 0 <= value <= 2**63 - 1:
            result[key] = value
    for key in ("maxQuantity", "purchasedQuantity"):
        value = row.get(key)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and 0 <= value <= 2**63 - 1
            and math.isfinite(value)
        ):
            result[key] = value
    for key in ("isOffchain", "isCollectionOffer", "rejectFromGlobalTop", "isPriceChange"):
        if type(row.get(key)) is bool:
            result[key] = row[key]
    for key in ("sale", "typeData"):
        if isinstance(row.get(key), dict):
            keep = (
                {
                    "type",
                    "fullPrice",
                    "currency",
                    "marketplaceFee",
                    "royaltyAmount",
                    "version",
                    "contractType",
                    "contractAddress",
                }
                if key == "sale"
                else {
                    "type",
                    "price",
                    "priceNano",
                    "currency",
                    "rejectFromGlobalTop",
                    "isPriceChange",
                    "version",
                }
            )
            nested = safe_item({name: value for name, value in row[key].items() if name in keep})
            result[key] = {name: value for name, value in nested.items() if name in keep}
    attributes = row.get("attributes")
    if isinstance(attributes, list):
        safe_attributes = []
        for attribute in attributes[:64]:
            if not isinstance(attribute, dict):
                continue
            clean: dict[str, Any] = {}
            for key in ("traitType", "trait_type", "trait", "value"):
                value = _text(attribute.get(key), 256)
                if value is not None:
                    clean[key] = value
            values = attribute.get("values")
            if isinstance(values, list):
                clean["values"] = [
                    value for item in values[:64] if (value := _text(item, 256)) is not None
                ]
            for key in ("rarityPercent", "maxShapeCount"):
                if key in attribute:
                    clean.update(safe_item({key: attribute[key]}))
            if clean:
                safe_attributes.append(clean)
        result["attributes"] = safe_attributes
    if isinstance(row.get("warning"), dict):
        warning = _text(row["warning"].get("type"), 128)
        if warning:
            result["warning"] = {"type": warning}
    return result


class GetgemsUnavailable(SourceUnavailable):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class GetgemsAdapter(ConfiguredMarket):
    source = "getgems"
    capabilities = Capabilities(supports_sales_history=True, supports_offers=True)

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        super().__init__(settings)
        self.client = ReadApi(
            settings.getgems_api_key,
            transport,
            request_gap_seconds=max(1, settings.request_interval_seconds),
        )
        self.last_quality: dict[str, int | str] = {}

    @property
    def cooldown_remaining_seconds(self) -> float:
        try:
            return max(0, self.client.rate_state()["cooldown_until_epoch_seconds"] - time.time())
        except RuntimeError:
            return 0

    async def healthcheck(self) -> str:
        key = self.settings.getgems_api_key
        return (
            "ok"
            if (
                self.settings.getgems_enabled
                and key
                and key.get_secret_value().strip()
                and self.scopes
                and all(
                    scope.telegram_slug_prefix and ADDRESS.fullmatch(scope.source_collection_id)
                    for scope in self.scopes.values()
                )
            )
            else "disabled"
        )

    def normalize(
        self,
        row: dict[str, Any],
        scope: MarketScope,
        at: datetime,
    ) -> ListingObservation:
        if (
            not isinstance(row, dict)
            or not scope.telegram_slug_prefix
            or _address(row.get("collectionAddress")) != scope.source_collection_id
        ):
            raise ValueError("getgems_collection_mismatch")
        address = _address(row.get("address"))
        if row.get("nftAddress") not in (None, address):
            raise ValueError("getgems_asset_identity_mismatch")
        if row.get("kind") not in {"CollectionItem", "OffchainNft"}:
            raise ValueError("getgems_gift_kind_unsupported")
        name = row.get("name")
        match = (
            re.fullmatch(re.escape(scope.name) + r" #([1-9][0-9]{0,9})", name)
            if isinstance(name, str)
            else None
        )
        if match is None:
            raise ValueError("getgems_gift_name_mismatch")
        serial = number(match[1])
        slug = f"{scope.telegram_slug_prefix}-{serial}"
        for field in ("telegramSlug", "telegram_slug"):
            if field in row and row[field] != slug:
                raise ValueError("getgems_telegram_identity_mismatch")
        if row.get("warning") is not None:
            raise ValueError("getgems_suspicious_warning")
        sale = row.get("sale")
        if not isinstance(sale, dict) or sale.get("type") != "FixPriceSale":
            raise ValueError("getgems_fixed_price_required")
        if sale.get("currency") != "TON" or row.get("currency", "TON") != "TON":
            raise ValueError("getgems_currency_unsupported")
        version = _text(sale.get("version"))
        if version is None or sale.get("contractType") not in {
            "telemint",
            "offchain",
            "sale-contract",
        }:
            raise ValueError("getgems_sale_contract_invalid")
        native, price = _price(sale.get("fullPrice"))
        raw_attributes = row.get("attributes", [])
        if not isinstance(raw_attributes, list) or len(raw_attributes) > 64:
            raise ValueError("getgems_attributes_invalid")
        attributes = []
        seen = set()
        for attribute in raw_attributes:
            if not isinstance(attribute, dict):
                raise ValueError("getgems_attributes_invalid")
            trait = attribute.get("traitType")
            if not isinstance(trait, str):
                raise ValueError("getgems_attributes_invalid")
            kind = KINDS.get(trait)
            if kind is None:
                continue
            if kind in seen or _text(attribute.get("value"), 256) is None:
                raise ValueError("getgems_attribute_conflict")
            seen.add(kind)
            attributes.append(
                label_attribute(
                    kind,
                    attribute["value"],
                    _rarity(attribute.get("rarityPercent")),
                )
            )
        endpoint = (
            "/v1/nfts/offchain/on-sale/" if row["kind"] == "OffchainNft" else "/v1/nfts/on-sale/"
        ) + scope.source_collection_id
        url, url_basis = listing_link(row, self.source, address, scope.source_collection_id)
        return ListingObservation(
            identity=GiftIdentity(
                source=self.source,
                source_gift_id=address,
                telegram_slug=slug,
                collection_id=scope.collection_id,
                collection=scope.name,
                number=serial,
                collection_verified=True,
            ),
            source_listing_id=address,
            attributes=tuple(attributes),
            currency="TON",
            raw_price=price,
            price=price,
            price_ton=price,
            observed_at=at,
            listed_at=None,
            seller=None,
            listing_url=url,
            provenance={
                "listing_url_basis": url_basis,
                **self.provenance(scope, endpoint, "getgems-ordinary-readapi-v1"),
                "identity_basis": "verified_collection_name_number_and_telegram_slug_prefix",
                "raw_full_price_nano": native,
                "price_unit": "nano_TON_divided_by_1000000000",
                "sale_version": version,
                "sale_contract_type": sale["contractType"],
                **(
                    {"sale_contract_address": sale["contractAddress"]}
                    if isinstance(sale.get("contractAddress"), str)
                    and ADDRESS.fullmatch(sale["contractAddress"])
                    else {}
                ),
                "custody_kind": row["kind"],
                "rarity_basis": "percent_times_ten_exact_else_unknown",
            },
        )

    async def get_listings(self, collection_id: str) -> ListingBatch:
        if await self.healthcheck() != "ok":
            raise GetgemsUnavailable("getgems_disabled")
        scope = self.scope(collection_id)
        listings: dict[str, ListingObservation] = {}
        quality: dict[str, int | str] = {
            "pages": 0,
            "fetched": 0,
            "rejected": 0,
            "duplicates": 0,
            "errors": 0,
            "complete": 0,
            "pagination": "partial",
            "error_code": "coverage_unverified",
        }
        stop_source = False
        for label, prefix in (
            ("onchain", "/v1/nfts/on-sale/"),
            ("offchain", "/v1/nfts/offchain/on-sale/"),
        ):
            cursor = None
            seen_cursors: set[str] = set()
            route_code = "page_cap"
            for _ in range(self.settings.getgems_pages_per_scope):
                try:
                    result = await self.client.read(
                        prefix + scope.source_collection_id,
                        limit=100,
                        after=cursor,
                    )
                    if result.get("status") != "OK":
                        status = result.get("status")
                        code = status.lower() if status in SAFE_STATUSES else "read_unavailable"
                        raise GetgemsUnavailable("getgems_" + code)
                    rows, next_cursor = page(result.get("payload"))
                    quality["pages"] = int(quality["pages"]) + 1
                    quality["fetched"] = int(quality["fetched"]) + len(rows)
                    at = utcnow()
                    for row in rows:
                        try:
                            item = self.normalize(row, scope, at)
                        except (KeyError, ValueError, TypeError, AttributeError):
                            quality["rejected"] = int(quality["rejected"]) + 1
                            continue
                        if item.source_listing_id in listings:
                            quality["duplicates"] = int(quality["duplicates"]) + 1
                            previous = listings[item.source_listing_id]
                            if previous.identity.canonical_key != item.identity.canonical_key:
                                quality["rejected"] = int(quality["rejected"]) + 1
                                quality["error_code"] = "identity_conflict"
                                continue
                        listings[item.source_listing_id] = item
                    if next_cursor is None:
                        route_code = "coverage_unverified"
                        break
                    if next_cursor in seen_cursors:
                        route_code = "cursor_loop"
                        break
                    seen_cursors.add(next_cursor)
                    if not rows:
                        route_code = "empty_cursor_page"
                        break
                    cursor = next_cursor
                except GetgemsUnavailable as exc:
                    route_code = exc.code
                    quality["errors"] = int(quality["errors"]) + 1
                    stop_source = exc.code in {
                        "getgems_rate_limited",
                        "getgems_auth_rejected",
                        "getgems_auth_key_required",
                        "getgems_access_denied",
                    }
                    break
                except (KeyError, ValueError, TypeError):
                    route_code = "schema_changed"
                    quality["errors"] = int(quality["errors"]) + 1
                    break
                except Exception:
                    route_code = "read_unavailable"
                    quality["errors"] = int(quality["errors"]) + 1
                    break
            quality[f"{label}_error_code"] = route_code
            if route_code != "coverage_unverified" and (
                stop_source or quality["error_code"] in {"coverage_unverified", "page_cap"}
            ):
                quality["error_code"] = route_code
            if stop_source:
                break
        self.last_quality = quality
        if not quality["pages"] and quality["errors"]:
            raise GetgemsUnavailable("getgems_read_unavailable")
        if quality["rejected"] and quality["error_code"] == "coverage_unverified":
            quality["error_code"] = "malformed_records"
        return ListingBatch(
            source=self.source,
            collection_id=collection_id,
            observed_at=utcnow(),
            listings=tuple(listings.values()),
            complete=False,
            quality=quality,
        )

    async def close(self) -> None:
        await self.client.close()
