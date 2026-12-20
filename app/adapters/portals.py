from typing import Any

import httpx

from app.adapters.base import SourceUnavailable
from app.adapters.http import ReadOnlyHTTP
from app.adapters.listing_links import listing_link
from app.adapters.marketplace import (
    ConfiguredMarket,
    amount,
    identifier,
    integral_rarity,
    label_attribute,
    timestamp,
)
from app.config import MarketScope, Settings
from app.domain import ListingBatch, ListingObservation, utcnow


class PortalsAdapter(ConfiguredMarket):
    """Experimental contract, disabled until operator supplies auth and verified mappings."""

    source = "portals"
    origin = "https://portal-market.com"
    endpoint = "/api/nfts/search"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(settings)
        token = settings.portals_auth_token
        self.http = ReadOnlyHTTP(
            self.origin,
            frozenset({("GET", self.endpoint)}),
            settings,
            headers={"Authorization": token.get_secret_value()} if token else {},
            transport=transport,
        )

    async def healthcheck(self) -> str:
        return (
            "ok"
            if (
                self.settings.portals_enabled
                and self.scopes
                and self.settings.portals_auth_token
                and self.settings.portals_auth_token.get_secret_value()
            )
            else "disabled"
        )

    def normalize(self, row: dict[str, Any], scope: MarketScope, at) -> ListingObservation:
        if (
            not isinstance(row, dict)
            or identifier(row["collection_id"]) != scope.source_collection_id
        ):
            raise ValueError("Collection filter mismatch")
        if row["status"] != "listed" or row.get("bundle_id"):
            raise ValueError("Not a standalone active listing")
        if row.get("currency", "TON") != "TON" or row.get("asset", "TON") != "TON":
            raise ValueError("Unsupported currency")
        if row.get("premarket") or row.get("premarket_status") not in (None, "without_premarket"):
            raise ValueError("Unsupported premarket listing")
        attrs = row["attributes"]
        if not isinstance(attrs, list):
            raise ValueError("Invalid attributes")
        attributes = []
        kinds = {"model": "model", "backdrop": "backdrop", "symbol": "symbol"}
        seen = set()
        for attr in attrs:
            kind = kinds.get(attr["type"].lower())
            if kind is None:
                continue
            if kind in seen:
                raise ValueError("Duplicate attribute kind")
            seen.add(kind)
            attributes.append(
                label_attribute(
                    kind,
                    attr["value"],
                    integral_rarity(attr.get("rarity_per_mille")),
                )
            )
        price = amount(row["price"])
        gift = self.identity(scope, row["id"], row["external_collection_number"])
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
            listed_at=timestamp(row.get("listed_at")),
            listing_url=url,
            provenance={
                "listing_url_basis": url_basis,
                **self.provenance(scope, self.endpoint, "aportalsmp-search-v1"),
                "currency_basis": "public_ui_GRAM_same_native_TON_coin_no_conversion",
                "currency_evidence": "docs/evidence/phase2-portals-public-price-unit.json",
            },
        )

    async def get_listings(self, collection_id: str) -> ListingBatch:
        if await self.healthcheck() != "ok":
            raise SourceUnavailable("Portals disabled")
        scope = self.scope(collection_id)
        limit = min(self.settings.page_size, 20)
        listings = {}
        pages = rejected = duplicates = 0
        error_code = "page_cap"
        for page in range(self.settings.max_pages):
            try:
                data = await self.http.request(
                    "GET",
                    self.endpoint,
                    params={
                        "offset": page * limit,
                        "limit": limit,
                        "sort_by": "listed_at desc",
                        "status": "listed",
                        "collection_ids": scope.source_collection_id,
                        "exclude_bundled": "true",
                        "premarket_status": "without_premarket",
                    },
                )
                rows = data["results"]
                if not isinstance(rows, list) or len(rows) > limit:
                    raise ValueError("Unexpected results shape")
                pages += 1
                at = utcnow()
                for row in rows:
                    try:
                        item = self.normalize(row, scope, at)
                    except (KeyError, ValueError, TypeError, AttributeError):
                        rejected += 1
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
        return ListingBatch(
            source=self.source,
            collection_id=collection_id,
            observed_at=utcnow(),
            listings=tuple(listings.values()),
            complete=False,
            quality={
                "pages": pages,
                "rejected": rejected,
                "duplicates": duplicates,
                "error_code": (
                    "malformed_records"
                    if rejected and error_code in {"coverage_unverified", "page_cap"}
                    else error_code
                ),
            },
        )

    async def close(self):
        await self.http.close()
