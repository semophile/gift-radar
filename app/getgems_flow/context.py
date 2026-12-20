"""Pure current-offer context. Offers are not sales or guaranteed executable liquidity."""

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from app.getgems_flow.metrics import Candidate

NANO = Decimal(1_000_000_000)


def integer(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    try:
        number = Decimal(str(value))
        return (
            number
            if number.is_finite() and number >= 0 and number == number.to_integral_value()
            else None
        )
    except (InvalidOperation, ValueError):
        return None


def fee_context(data: Mapping[str, Any], *, listing: bool = False) -> dict:
    """Exact native nano components; no assumptions about fees on historical SOLD."""
    names = (
        ("fullPrice", "marketplaceFee", "royaltyAmount")
        if listing
        else ("fullPrice", "profitPrice", "feePrice", "royaltyPrice")
    )
    raw = {name: integer(data.get(name)) for name in names}
    result: dict[str, Any] = {
        "currency": data.get("currency"),
        "status": "UNKNOWN",
        "buyer_paid": None,
        "seller_net": None,
        "fee": None,
        "royalty": None,
        "basis": "current_listing_components" if listing else "current_offer_components",
        "historical_sale_fee_inferred": False,
    }
    if data.get("currency") != "TON":
        result["reason"] = "UNVERIFIED_CURRENCY_UNIT"
        return result
    # Work at a precision sufficient for every integer, including adversarial large asks.
    with localcontext() as ctx:
        ctx.prec = max(28, sum(len(str(v)) for v in raw.values() if v is not None) + 10)
        full = raw["fullPrice"]
        fee = raw["marketplaceFee" if listing else "feePrice"]
        royalty = raw["royaltyAmount" if listing else "royaltyPrice"]
        net = None
        if full is not None and fee is not None and royalty is not None:
            net = full - fee - royalty if listing else raw["profitPrice"]
        if full is not None and full > 0:
            result["buyer_paid"] = full / NANO
        result["fee"] = fee / NANO if fee is not None else None
        result["royalty"] = royalty / NANO if royalty is not None else None
        if any(v is None for v in raw.values()):
            result["reason"] = "MISSING_OR_INVALID_COMPONENT"
        elif (
            full is None
            or full <= 0
            or net is None
            or net < 0
            or fee is None
            or royalty is None
            or full != net + fee + royalty
        ):
            result.update(status="CONFLICT", reason="COMPONENT_ALGEBRA_CONFLICT")
        else:
            result.update(status="VERIFIED", seller_net=net / NANO, reason="TON_NANO_ALGEBRA")
    return result


def restriction_status(
    data: Mapping[str, Any], candidate: Candidate, attributes: Mapping[str, str]
) -> str:
    if data.get("collectionAddress") != candidate.collection:
        return "IDENTITY_MISMATCH"
    scope = data.get("isCollectionOffer")
    if type(scope) is not bool:
        return "UNKNOWN_SCOPE"
    if not scope and data.get("nftAddress") != candidate.asset:
        return "IDENTITY_MISMATCH"
    if scope and data.get("nftAddress") not in (None, ""):
        return "UNKNOWN_SCOPE"
    restrictions = data.get("attributes", [])
    if not isinstance(restrictions, list):
        return "UNKNOWN_RESTRICTIONS"
    seen = set()
    for restriction in restrictions:
        if not isinstance(restriction, dict) or set(restriction) != {"trait", "values"}:
            return "UNKNOWN_RESTRICTIONS"
        trait, values = restriction["trait"], restriction["values"]
        if (
            not isinstance(trait, str)
            or trait not in ("Model", "Backdrop", "Symbol")
            or trait in seen
        ):
            return "UNKNOWN_RESTRICTIONS"
        seen.add(trait)
        if (
            not isinstance(values, list)
            or not values
            or not all(isinstance(v, str) and v for v in values)
        ):
            return "UNKNOWN_RESTRICTIONS"
        if trait not in attributes:
            return "UNKNOWN_ATTRIBUTES"
        if attributes[trait] not in values:
            return "ATTRIBUTE_MISMATCH"
    return "APPLICABLE"


def applicable_offers(
    rows: Iterable[Any],
    candidate: Candidate,
    cutoff: datetime,
    stale_seconds: float,
    *,
    attributes: Mapping[str, str] | None = None,
    is_offchain: bool | None = None,
    coverage_complete: bool = False,
) -> dict:
    """Rows expose id/payload/observed_at/ingested_at/event_at/source IDs.

    Latest correction is chosen globally before identity/currency filtering. Missing
    provider event clocks fall back to observed_at explicitly, not fictitious creation time.
    """
    if cutoff.tzinfo is None or stale_seconds < 0:
        raise ValueError("aware_cutoff_and_nonnegative_freshness_required")
    latest: dict[str, Any] = {}
    rejects: Counter[str] = Counter()
    for row in rows:
        data = row.payload.get("data", {})
        if not isinstance(data, dict):
            rejects["INVALID_PAYLOAD"] += 1
            continue
        key = data.get("offerAddress")
        event_at = getattr(row, "event_at", None) or row.observed_at
        clocks = (event_at, row.observed_at, row.ingested_at)
        if not all(isinstance(t, datetime) and t.tzinfo is not None for t in clocks):
            rejects["INVALID_CLOCK"] += 1
            continue
        if row.observed_at > row.ingested_at or max(clocks) > cutoff:
            rejects["NOT_KNOWN_AS_OF"] += 1
            continue
        if not isinstance(key, str) or not key:
            rejects["MISSING_OFFER_ID"] += 1
            continue
        old = latest.get(key)
        if old is None or (row.ingested_at, row.observed_at, str(row.id)) > (
            old.ingested_at,
            old.observed_at,
            str(old.id),
        ):
            latest[key] = row
    items = []
    attrs = (
        attributes
        if attributes is not None
        else {
            k: v
            for k, v in (("Model", candidate.model), ("Backdrop", candidate.backdrop))
            if v is not None
        }
    )
    for key, row in sorted(latest.items()):
        data = row.payload["data"]
        reason = restriction_status(data, candidate, attrs)
        if reason == "APPLICABLE" and (
            row.source_collection_id != data.get("collectionAddress")
            or (not data["isCollectionOffer"] and row.source_asset_id != data.get("nftAddress"))
        ):
            reason = "PROVENANCE_IDENTITY_CONFLICT"
        if reason == "APPLICABLE" and data.get("currency") != candidate.currency:
            reason = "CURRENCY_MISMATCH"
        if reason == "APPLICABLE" and cutoff - row.observed_at > timedelta(seconds=stale_seconds):
            reason = "STALE"
        expiry = data.get("finishAt")
        if reason == "APPLICABLE" and (
            type(expiry) is not int or expiry <= int(cutoff.timestamp() * 1000)
        ):
            reason = "EXPIRED_OR_INVALID_EXPIRY_MS"
        if reason == "APPLICABLE" and data.get("isCompleted", False) is not False:
            reason = "COMPLETED_OR_UNKNOWN_STATUS"
        if reason == "APPLICABLE" and (
            is_offchain is None or type(data.get("isOffchain")) is not bool
        ):
            reason = "UNKNOWN_ASSET_DOMAIN"
        elif reason == "APPLICABLE" and data["isOffchain"] != is_offchain:
            reason = "ASSET_DOMAIN_MISMATCH"
        if reason == "APPLICABLE" and data["isCollectionOffer"]:
            purchased, maximum = (
                integer(data.get("purchasedQuantity")),
                integer(data.get("maxQuantity")),
            )
            if purchased is None or maximum is None:
                reason = "UNKNOWN_QUANTITY"
            elif maximum <= purchased:
                reason = "EXHAUSTED_QUANTITY"
        fees = fee_context(data)
        if reason == "APPLICABLE" and fees["status"] != "VERIFIED":
            reason = "UNKNOWN_OR_CONFLICTING_FEES"
        if reason != "APPLICABLE":
            rejects[reason] += 1
            continue
        items.append(
            {
                "offer_id": key,
                "evidence_id": str(row.id),
                "scope": "collection" if data["isCollectionOffer"] else "nft",
                "observed_at": row.observed_at,
                "ingested_at": row.ingested_at,
                "event_at": getattr(row, "event_at", None),
                "event_clock_basis": "provider" if getattr(row, "event_at", None) else "observed",
                "freshness_seconds": (cutoff - row.observed_at).total_seconds(),
                "finish_at_ms": expiry,
                "fees": fees,
                "execution_confirmed": False,
                "attributes": data.get("attributes", []),
            }
        )
    return {
        "items": items,
        "count_observed_applicable": len(items),
        "rejections": dict(rejects),
        "coverage_complete": coverage_complete,
        "missing_is": "UNKNOWN",
        "as_of": cutoff,
        "best_buyer_paid": max((i["fees"]["buyer_paid"] for i in items), default=None),
        "best_seller_net": max((i["fees"]["seller_net"] for i in items), default=None),
        "offers_are_sales": False,
        "guaranteed_fill": False,
    }
