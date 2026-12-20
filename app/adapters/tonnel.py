import json
import re
from collections import Counter
from decimal import Decimal
from typing import Any

import httpx

from app.adapters.base import SourceUnavailable
from app.adapters.http import MarketHTTPError, ReadOnlyHTTP
from app.adapters.listing_links import listing_link
from app.adapters.marketplace import ConfiguredMarket, amount, identifier, label_attribute
from app.adapters.tonnel_transport import TonnelTransport
from app.config import MarketScope, Settings
from app.domain import ListingBatch, ListingObservation, utcnow


class TonnelAdapter(ConfiguredMarket):
    source = "tonnel"
    origin = "https://gifts2.tonnel.network"
    web_origin = "https://marketplace.tonnel.network"
    endpoint = "/api/pageGifts"

    @staticmethod
    def rejection_reason(row, scope, error) -> str:
        """Finite safe codes distinguish unsupported market types from corrupt data."""
        if not isinstance(row, dict):
            return "invalid_record_shape"
        if isinstance(error, KeyError):
            return "missing_required_field"
        if row.get("name") != scope.name:
            return "collection_mismatch"
        if row.get("asset") != "TON":
            return "unsupported_currency"
        if row.get("status") != "forsale":
            return "not_for_sale"
        for field in (
            "buyer",
            "refunded",
            "premarket",
            "telegramMarketplace",
            "bundleData",
            "underLoan",
            "auction",
            "dutchAuctionData",
            "premarketData",
        ):
            if row.get(field):
                return "excluded_" + field
        known = {
            "Malformed attribute": "invalid_attribute",
            "Invalid attribute label": "invalid_attribute",
            "Unsupported native gift ID": "invalid_native_id",
            "Invalid source identifier": "invalid_identity",
            "Invalid collectible number": "invalid_serial",
            "Collectible number exceeds database range": "invalid_serial",
            "Price must use exact decimal input": "invalid_price",
            "Invalid amount": "invalid_price",
            "Amount exceeds database precision": "invalid_price",
        }
        return known.get(str(error), "invalid_record")

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(settings)
        self._transport_basis = "curl-cffi-chrome-v1" if transport is None else "injected_transport"
        # POST here is the provider's read-only query endpoint, not a trade operation.
        self.http = ReadOnlyHTTP(
            self.origin,
            frozenset({("POST", self.endpoint)}),
            settings,
            headers={"Origin": self.web_origin, "Referer": f"{self.web_origin}/"},
            transport=transport if transport is not None else TonnelTransport(settings),
        )

    async def healthcheck(self) -> str:
        return "ok" if self.settings.tonnel_enabled and self.scopes else "disabled"

    def normalize(self, row: dict[str, Any], scope: MarketScope, at) -> ListingObservation:
        if not isinstance(row, dict) or row["name"] != scope.name:
            raise ValueError("Collection query mismatch")
        if row["asset"] != "TON" or row["status"] != "forsale":
            raise ValueError("Unsupported quote")
        if (
            row.get("buyer")
            or row.get("refunded")
            or row.get("premarket")
            or row.get("telegramMarketplace")
            or row.get("bundleData")
            or row.get("underLoan")
            or row.get("auction")
            or row.get("dutchAuctionData")
            or row.get("premarketData")
        ):
            raise ValueError("Unsupported listing scope")
        # Native IDs are strings in persistence, unlike the canonical int32 serial.
        if not re.fullmatch(r"[1-9][0-9]*", identifier(row["gift_id"])):
            raise ValueError("Unsupported native gift ID")
        attributes = []
        for kind in ("model", "backdrop", "symbol"):
            label = row.get(kind)
            if label is None:
                continue
            if not isinstance(label, str):
                raise ValueError("Malformed attribute")
            match = re.fullmatch(r"(.+) \(([0-9]+(?:\.[0-9]+)?)%\)", label)
            rarity = None
            if match:
                label = match[1]
                rate = amount(match[2]) * 10
                if rate <= 1000 and rate == int(rate):
                    rarity = int(rate)
            attributes.append(label_attribute(kind, label, rarity))
        price = amount(row["price"])
        gift = self.identity(scope, row["gift_id"], row["gift_num"])
        url, url_basis = listing_link(row, self.source, gift.source_gift_id)
        return ListingObservation(
            identity=gift,
            source_listing_id=gift.source_gift_id,
            attributes=tuple(attributes),
            currency="TON",
            raw_price=price,
            price=price,
            price_ton=price,
            observed_at=at,
            listing_url=url,
            provenance={
                "listing_url_basis": url_basis,
                **self.provenance(scope, self.endpoint, "tonnelmp-pageGifts-v1"),
                "transport": self._transport_basis,
            },
        )

    async def get_listings(self, collection_id: str) -> ListingBatch:
        if await self.healthcheck() != "ok":
            raise SourceUnavailable("Tonnel disabled")
        scope = self.scope(collection_id)
        limit = min(self.settings.page_size, 30)
        listings = {}
        pages = rejected = duplicates = 0
        received = 0
        rejection_reasons: Counter = Counter()
        error_code = "page_cap"
        for page in range(1, self.settings.max_pages + 1):
            try:
                rows = await self.http.request(
                    "POST",
                    self.endpoint,
                    json={
                        "page": page,
                        "limit": limit,
                        "ref": 0,
                        "price_range": None,
                        "user_auth": self.settings.tonnel_auth_data.get_secret_value()
                        if self.settings.tonnel_auth_data
                        else "",
                        "filter": json.dumps(
                            {
                                "price": {"$exists": True},
                                "buyer": {"$exists": False},
                                "asset": "TON",
                                "gift_name": scope.name,
                            }
                        ),
                        "sort": json.dumps({"message_post_time": -1, "gift_id": -1}),
                    },
                )
                if isinstance(rows, dict) and str(rows.get("message", "")).lower() in {
                    "invalid auth data",
                    "unauthorized",
                    "invalid user_auth",
                    "invalid token",
                }:
                    raise MarketHTTPError("authentication_failed")
                if not isinstance(rows, list) or len(rows) > limit:
                    raise ValueError("Unexpected results shape")
                pages += 1
                received += len(rows)
                at = utcnow()
                for row in rows:
                    try:
                        item = self.normalize(row, scope, at)
                    except (KeyError, ValueError, TypeError, AttributeError) as exc:
                        rejected += 1
                        rejection_reasons[self.rejection_reason(row, scope, exc)] += 1
                        continue
                    if item.source_listing_id in listings:
                        duplicates += 1
                        continue
                    listings[item.source_listing_id] = item
                if duplicates:
                    error_code = "unstable_pagination"
                    break
                if len(rows) < limit:
                    error_code = "coverage_unverified"
                    break
            except SourceUnavailable as exc:
                if not listings:
                    raise
                error_code = getattr(exc, "code", "source_unavailable")
                break
            except (KeyError, ValueError, TypeError):
                error_code = "schema_changed"
                break
        if rejected and error_code in {"coverage_unverified", "page_cap"}:
            error_code = (
                "excluded_records"
                if all(
                    reason.startswith("excluded_")
                    or reason in {"unsupported_currency", "not_for_sale"}
                    for reason in rejection_reasons
                )
                else "malformed_records"
            )
        return ListingBatch(
            source=self.source,
            collection_id=collection_id,
            observed_at=utcnow(),
            listings=tuple(listings.values()),
            complete=False,
            quality={
                "pages": pages,
                "rejected": rejected,
                "received": received,
                "accepted_unique": len(listings),
                "rejection_fraction": str(Decimal(rejected) / received) if received else "unknown",
                "rejected_by_reason": json.dumps(dict(sorted(rejection_reasons.items()))),
                "duplicates": duplicates,
                "error_code": error_code,
            },
        )

    async def close(self):
        await self.http.close()
