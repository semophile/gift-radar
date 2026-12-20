"""Strict identity and comparable quality, deliberately independent of trading scores."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import combinations
from statistics import median
from uuid import UUID

from app.analytics.robust import quantile

CONFIRMED = "CANONICAL_CONFIRMED"
PROBABLE = "CANONICAL_PROBABLE"
CONFLICT = "CANONICAL_CONFLICT"
UNRESOLVED = "UNRESOLVED"
VERSION = "canonical-evidence-v1"
D = Decimal


def attribute_conflicts(attributes: dict[str, dict[str, str]]) -> list[str]:
    return sorted(
        kind
        for kind in ("model", "backdrop", "symbol")
        if len({" ".join(a[kind].split()).casefold() for a in attributes.values() if a.get(kind)})
        > 1
    )


def classify(
    *,
    verified_mapping: bool,
    official_slug: bool,
    collection_verified: bool,
    conflicts: list[str],
    prior_conflict: bool = False,
) -> tuple[str, str | None]:
    if conflicts:
        return CONFLICT, "conflicting_attributes:" + ",".join(conflicts)
    if prior_conflict:
        return CONFLICT, "prior_conflict_requires_authoritative_resolution"
    if official_slug or (verified_mapping and collection_verified):
        return CONFIRMED, None
    if collection_verified:
        return PROBABLE, None
    return UNRESOLVED, None


@dataclass(frozen=True)
class Ask:
    gift_id: UUID
    source: str
    listing_id: str
    collection_id: str
    number: int
    currency: str
    price: Decimal
    observed_at: datetime
    ingested_at: datetime
    identity_status: str
    attributes: dict[str, str] = field(default_factory=dict)
    partial: bool = True


def spreads(
    asks: list[Ask], at: datetime, stale_seconds: int = 900, max_skew_seconds: int = 300
) -> list[dict]:
    eligible = [
        q
        for q in asks
        if q.identity_status == CONFIRMED and q.observed_at <= at and q.ingested_at <= at
    ]
    best: dict[tuple[UUID, str, str], Ask] = {}
    for quote in eligible:
        key = quote.gift_id, quote.currency, quote.source
        old = best.get(key)
        if old is None or quote.price < old.price:
            best[key] = quote
    output = []
    groups: dict[tuple[UUID, str], list[Ask]] = {}
    for quote in best.values():
        groups.setdefault((quote.gift_id, quote.currency), []).append(quote)
    pairs = (pair for group in groups.values() for pair in combinations(group, 2))
    for a, b in pairs:
        if a.gift_id != b.gift_id or a.currency != b.currency or a.source == b.source:
            continue
        if a.collection_id != b.collection_id or a.number != b.number:
            continue
        if attribute_conflicts({a.source: a.attributes, b.source: b.attributes}):
            continue
        skew = abs((a.observed_at - b.observed_at).total_seconds())
        ages = [(at - q.observed_at).total_seconds() for q in (a, b)]
        fresh = max(ages) <= stale_seconds and skew <= max_skew_seconds
        low, high = sorted((a, b), key=lambda q: q.price)
        output.append(
            {
                "canonical_gift_id": str(a.gift_id),
                "collection": a.collection_id,
                "number": a.number,
                "attributes": a.attributes,
                "status": "OBSERVED_SAME_GIFT_SPREAD" if fresh else "STALE_CROSS_SOURCE_COMPARISON",
                "currency": a.currency,
                "source_a": a.source,
                "source_b": b.source,
                "source_a_ask": str(a.price),
                "source_b_ask": str(b.price),
                "source_a_observed_at": a.observed_at.isoformat(),
                "source_b_observed_at": b.observed_at.isoformat(),
                "source_a_age_seconds": ages[0],
                "source_b_age_seconds": ages[1],
                "skew_seconds": skew,
                "raw_spread": str(high.price - low.price),
                "percentage_spread": str((high.price - low.price) / low.price * 100)
                if low.price > 0
                else None,
                "normalized_currency": None,
                "fx_provenance": None,
                "fees": None,
                "potentially_executable": False,
                "actionable": False,
                "execution_assumptions": "purchase/relist/transfer/fees/settlement unverified",
                "limitations": [
                    "observed asks only",
                    "partial source coverage",
                    "no sales liquidity evidence",
                ],
            }
        )
    return sorted(
        output,
        key=lambda item: (
            item["canonical_gift_id"],
            item["currency"],
            item["source_a"],
            item["source_b"],
        ),
    )


def comparable_levels(
    target: Ask, asks: list[Ask], at: datetime, stale_seconds: int = 900, skew_seconds: int = 300
) -> list[dict]:
    """Report each cohort separately; never blend weak cohorts into an exact valuation."""
    output = []
    levels = [
        ("A", ()),
        ("B", ("model", "backdrop", "symbol")),
        ("C", ("model", "backdrop")),
        ("D", ("model", "symbol")),
        ("E", ("model",)),
        ("F", ()),
    ]
    for index, (level, kinds) in enumerate(levels):
        members = [
            q
            for q in asks
            if q.currency == target.currency
            and q.collection_id == target.collection_id
            and q.identity_status == CONFIRMED
            and q.observed_at <= at
            and q.ingested_at <= at
            and (
                (q.gift_id == target.gift_id and q.source != target.source)
                if level == "A"
                else q.gift_id != target.gift_id
            )
            and all(
                target.attributes.get(k) and q.attributes.get(k) == target.attributes[k]
                for k in kinds
            )
        ]
        stale = [q for q in members if (at - q.observed_at).total_seconds() > stale_seconds]
        fresh = [q for q in members if q not in stale]
        per_gift: dict[UUID, Decimal] = {}
        for quote in fresh:
            per_gift[quote.gift_id] = min(per_gift.get(quote.gift_id, quote.price), quote.price)
        prices = list(per_gift.values())
        center = median(prices) if prices else None
        mad = median([abs(p - center) for p in prices]) if center is not None else None
        q25 = quantile(prices, D(".25")) if prices else None
        q75 = quantile(prices, D(".75")) if prices else None
        outliers = [
            p
            for p in prices
            if center is not None
            and mad is not None
            and len(prices) >= 3
            and abs(p - center) > max(6 * mad, abs(center) * D(".5"), D(".000000001"))
        ]
        inliers = [p for p in prices if p not in outliers]
        dispersion = (
            (q75 - q25) / center if q25 is not None and q75 is not None and center else None
        )
        sources = sorted({q.source for q in fresh})
        skew = (
            (max(q.observed_at for q in fresh) - min(q.observed_at for q in fresh)).total_seconds()
            if fresh
            else None
        )
        stale_ratio = D(len(stale)) / len(members) if members else D(1)
        source_values: dict[str, dict[UUID, Decimal]] = {}
        for quote in fresh:
            if quote.price in outliers:
                continue
            values = source_values.setdefault(quote.source, {})
            values[quote.gift_id] = min(values.get(quote.gift_id, quote.price), quote.price)
        source_medians = {
            source: median(list(values.values()))
            for source, values in source_values.items()
            if values
        }
        agreement = D(".5") if len(source_medians) == 1 else D(0)
        if len(source_medians) >= 2:
            bounds = list(source_medians.values())
            span = max(bounds) - min(bounds)
            agreement = 1 / (1 + span / median(bounds)) if median(bounds) else D(int(span == 0))
        recency = (
            (
                sum(
                    (
                        max(D(0), 1 - D(str((at - q.observed_at).total_seconds())) / stale_seconds)
                        for q in fresh
                    ),
                    D(0),
                )
                / len(fresh)
            )
            if fresh
            else D(0)
        )
        factors = {
            "identity_specificity": D(6 - index) / 6,
            "sample_size": min(D(len(prices)) / 10, D(1)),
            "freshness": recency,
            "stale_ratio": 1 - stale_ratio,
            "source_agreement": agreement,
            "dispersion": 1 / (1 + dispersion) if dispersion is not None else D(0),
            "partial_scan": D(".5") if any(q.partial for q in fresh) else D(1),
            "cross_source_skew": D(1) if skew is not None and skew <= skew_seconds else D(0),
            "outlier_retention": D(len(inliers)) / len(prices) if prices else D(0),
        }
        quality = D(1)
        for factor in factors.values():
            quality *= factor
        output.append(
            {
                "level": level,
                "sample_size": len(prices),
                "observed_listing_count": len(members),
                "fresh_listing_count": len(fresh),
                "source_diversity": sources,
                "source_median_ask_proxies": {
                    source: str(value) for source, value in source_medians.items()
                },
                "source_agreement_basis": (
                    "robust per-source median agreement; single-source support penalized"
                ),
                "stale_ratio": str(stale_ratio),
                "cross_source_skew_seconds": skew,
                "median_ask_proxy": str(median(inliers)) if inliers else None,
                "raw_median": str(center) if center is not None else None,
                "q25": str(q25) if q25 is not None else None,
                "q75": str(q75) if q75 is not None else None,
                "mad": str(mad) if mad is not None else None,
                "dispersion": str(dispersion) if dispersion is not None else None,
                "outlier_count": len(outliers),
                "outlier_prices": [str(p) for p in outliers],
                "quality_score": str(quality),
                "quality_components": {k: str(v) for k, v in factors.items()},
                "quality_basis": "evidence quality proxy; not profit probability or trading score",
                "strong_underpricing_claim": False,
                "currency": target.currency,
            }
        )
    return output
