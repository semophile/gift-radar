"""Bounded pure projections. Provider SOLD is demand evidence, never execution proof."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median
from typing import Any

VERSION = "getgems-liquidity-v3-comparable-ladder"
WINDOWS = {"10m": 600, "1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800}


def amount(data: dict) -> tuple[str | None, Decimal | None, str]:
    """Only the existing verified TON nano contract is decoded; preserve currency."""
    currency = data.get("currency")
    currency = currency if isinstance(currency, str) and currency else None
    if currency != "TON" or data.get("priceNano") is None:
        return currency, None, "UNKNOWN_PRICE_UNIT"
    try:
        raw = Decimal(str(data["priceNano"]))
        if not raw.is_finite() or raw <= 0 or raw != raw.to_integral_value():
            return currency, None, "INVALID_PRICE"
        value = raw / Decimal(1_000_000_000)
        if data.get("price") is not None and Decimal(str(data["price"])) != value:
            return currency, None, "PRICE_UNIT_CONFLICT"
        return currency, value, "TON_NANO_CONTRACT"
    except (ArithmeticError, ValueError, TypeError):
        return currency, None, "INVALID_PRICE"


@dataclass(frozen=True)
class Event:
    evidence_id: str
    logical_id: str
    collection: str
    asset: str
    kind: str
    event_at: datetime
    observed_at: datetime
    ingested_at: datetime
    currency: str | None = None
    price: Decimal | None = None
    buyer_key: str | None = None
    seller_key: str | None = None
    attributes: tuple[tuple[str, str], ...] = ()
    attributes_known_at: datetime | None = None

    def __post_init__(self):
        if any(t.tzinfo is None for t in (self.event_at, self.observed_at, self.ingested_at)):
            raise ValueError("aware_clocks_required")
        if self.observed_at > self.ingested_at:
            raise ValueError("invalid_knowledge_clock")
        if not all((self.evidence_id, self.logical_id, self.collection, self.asset)):
            raise ValueError("native_identity_required")
        if self.price is not None and (not self.price.is_finite() or self.price <= 0):
            raise ValueError("invalid_price")


def latest(events: tuple[Event, ...], cutoff: datetime, *, limit: int = 10000) -> tuple[Event, ...]:
    if len(events) > limit:
        raise ValueError("flow_capacity_exceeded")
    chosen: dict[str, Event] = {}
    for event in events:
        if max(event.event_at, event.observed_at, event.ingested_at) > cutoff:
            continue
        old = chosen.get(event.logical_id)
        clock = (event.ingested_at, event.observed_at, event.evidence_id)
        if old is None or clock > (old.ingested_at, old.observed_at, old.evidence_id):
            chosen[event.logical_id] = event
    return tuple(sorted(chosen.values(), key=lambda e: (e.event_at, e.logical_id)))


def quantile(values: list[Decimal], fraction: Decimal) -> Decimal | None:
    if not values:
        return None
    values = sorted(values)
    rank = fraction * (len(values) - 1)
    index = int(rank)
    return values[index] + (values[min(index + 1, len(values) - 1)] - values[index]) * (
        rank - index
    )


def distribution(values: list[Decimal]) -> dict:
    center = median(values) if values else None
    return {
        "count": len(values),
        "p25": quantile(values, Decimal("0.25")),
        "p50": center,
        "p75": quantile(values, Decimal("0.75")),
        "p90": quantile(values, Decimal("0.90")),
        "mad": median([abs(v - center) for v in values]) if center is not None else None,
    }


def actors(rows: list[Event], field_name: str) -> dict:
    known = Counter(getattr(e, field_name) for e in rows if getattr(e, field_name))
    count = sum(known.values())
    return {
        "unique_known": len(known) if count else None,
        "known_events": count,
        "unknown_events": len(rows) - count,
        "largest_known_share": Decimal(max(known.values())) / count if count else None,
        "basis": "known_provider_pseudonyms_only",
    }


def summary(rows: list[Event], cutoff: datetime, minimum_sample: int) -> dict:
    prices = [e.price for e in rows if e.price is not None]
    times = sorted(e.event_at for e in rows)
    intervals = [
        Decimal(str((b - a).total_seconds())) for a, b in zip(times, times[1:], strict=False)
    ]
    return {
        "sales_count": len(rows),
        "priced_count": len(prices),
        "volume": sum(prices, Decimal(0)) if len(prices) == len(rows) else None,
        "known_priced_volume": sum(prices, Decimal(0)),
        "unique_sold_nfts": len({e.asset for e in rows}),
        "last_sale_age_seconds": (cutoff - times[-1]).total_seconds() if times else None,
        "price_distribution": distribution(prices),
        "inter_sale_seconds": distribution(intervals),
        "buyers": actors(rows, "buyer_key"),
        "sellers": actors(rows, "seller_key"),
        "status": "AVAILABLE"
        if len({e.asset for e in rows if e.price}) >= minimum_sample
        else "INSUFFICIENT_HISTORY",
        "evidence_ids": tuple(e.evidence_id for e in rows),
        "execution_confirmed": False,
    }


def project(
    events: tuple[Event, ...],
    collection: str,
    currency: str,
    cutoff: datetime,
    *,
    minimum_sample: int,
    coverage: dict | None = None,
) -> dict:
    if minimum_sample < 2:
        raise ValueError("minimum_sample_requires_multiple_assets")
    rows = [e for e in latest(events, cutoff) if e.collection == collection]
    sales = [e for e in rows if e.kind == "history_sold" and e.currency == currency]
    windows = {
        name: summary(
            [e for e in sales if cutoff - timedelta(seconds=seconds) < e.event_at],
            cutoff,
            minimum_sample,
        )
        for name, seconds in WINDOWS.items()
    }
    cohorts: dict[str, dict[str, dict]] = {"model": {}, "backdrop": {}, "model_backdrop": {}}
    grouped: dict[tuple[str, str], list[Event]] = {}
    for e in sales:
        if e.event_at <= cutoff - timedelta(days=7):
            continue
        attrs = (
            dict(e.attributes) if e.attributes_known_at and e.attributes_known_at <= cutoff else {}
        )
        for kind in ("model", "backdrop"):
            if attrs.get(kind):
                grouped.setdefault((kind, attrs[kind]), []).append(e)
        if attrs.get("model") and attrs.get("backdrop"):
            # Length-prefixed identity avoids ambiguous delimiters in metadata names.
            key = (
                f"{len(attrs['model'])}:{attrs['model']}"
                f"{len(attrs['backdrop'])}:{attrs['backdrop']}"
            )
            grouped.setdefault(("model_backdrop", key), []).append(e)
    for (kind, key), members in grouped.items():
        cohorts[kind][key] = summary(members, cutoff, minimum_sample)
    recent = [
        e.price for e in sales if e.price is not None and cutoff - timedelta(hours=1) < e.event_at
    ]
    prior = [
        e.price
        for e in sales
        if e.price is not None
        and cutoff - timedelta(hours=2) < e.event_at <= cutoff - timedelta(hours=1)
    ]
    trend = "UNKNOWN"
    if len(recent) >= minimum_sample and len(prior) >= minimum_sample:
        trend = (
            "FALLING"
            if median(recent) < median(prior)
            else ("RISING" if median(recent) > median(prior) else "STABLE")
        )
    return {
        "source": "getgems",
        "version": VERSION,
        "cutoff": cutoff.isoformat(),
        "basis": "GETGEMS_PROVIDER_SALES",
        "collection": collection,
        "currency": currency,
        "coverage": dict(coverage or {"complete": False, "state": "UNKNOWN"}),
        "windows": windows,
        "cohorts": cohorts,
        "price_trend": trend,
        "known_at_semantics": "event_at_observed_at_ingested_at_lte_cutoff",
        "event_counts": dict(
            Counter(e.kind for e in rows if e.event_at > cutoff - timedelta(days=7))
        ),
        "active_inventory": None,
        "offer_context": None,
    }


@dataclass(frozen=True)
class DecisionPolicy:
    """Thresholds must be explicitly supplied from a measured, versioned calibration."""

    calibration_id: str
    minimum_hourly_sales: int
    minimum_comparables: int
    minimum_discount: Decimal
    stale_seconds: int
    discount_cohort: str = "EXACT_COMBO"
    comparable_window_seconds: int = 604800

    def __post_init__(self):
        if not self.calibration_id or self.minimum_hourly_sales < 2:
            raise ValueError("explicit_calibration_required")
        if self.minimum_comparables < 2 or not 0 <= self.minimum_discount < 1:
            raise ValueError("invalid_comparable_policy")
        if self.discount_cohort not in (
            "EXACT_COMBO",
            "MODEL_LEVEL",
            "BACKDROP_LEVEL",
            "COLLECTION_LEVEL",
        ):
            raise ValueError("unknown_discount_cohort")
        if not 1 <= self.comparable_window_seconds <= 604800:
            raise ValueError("invalid_comparable_window")
        if self.stale_seconds <= 0:
            raise ValueError("invalid_freshness_policy")


@dataclass(frozen=True)
class Candidate:
    collection: str
    asset: str
    currency: str
    ask: Decimal
    observed_at: datetime
    ingested_at: datetime
    listing_url: str | None = None
    model: str | None = None
    backdrop: str | None = None

    def __post_init__(self):
        if not self.ask.is_finite() or self.ask <= 0:
            raise ValueError("invalid_candidate_ask")
        if self.observed_at.tzinfo is None or self.ingested_at.tzinfo is None:
            raise ValueError("aware_clocks_required")
        if self.observed_at > self.ingested_at:
            raise ValueError("invalid_knowledge_clock")


@dataclass(frozen=True)
class Decision:
    version: str
    cutoff: datetime
    collection: str
    asset: str
    decision: str
    reasons: tuple[str, ...]
    funnel: tuple[tuple[str, str], ...]
    evidence_ids: tuple[str, ...]
    reference: Decimal | None
    discount: Decimal | None
    calibration_id: str
    basis: str = "getgems_provider_liquidity"
    execution_confirmed: bool = False
    paper_only: bool = True
    context: tuple[tuple[str, Any], ...] = field(default_factory=tuple)


def select_comparables(
    candidate: Candidate, events: tuple[Event, ...], cutoff: datetime, policy: DecisionPolicy
) -> tuple[list[Event], dict]:
    """Prefer exact evidence; never invent related-backdrop similarity or sale labels."""
    collection = [
        e
        for e in latest(events, cutoff)
        if e.kind == "history_sold"
        and e.collection == candidate.collection
        and e.currency == candidate.currency
        and e.asset != candidate.asset
        and e.price is not None
        and e.price.is_finite()
        and e.price > 0
        and cutoff - timedelta(seconds=policy.comparable_window_seconds) < e.event_at
    ]

    def attrs(e):
        return (
            dict(e.attributes) if e.attributes_known_at and e.attributes_known_at <= cutoff else {}
        )

    tiers = [
        (
            "A",
            "EXACT_COMBO",
            "HIGH",
            [
                e
                for e in collection
                if candidate.model
                and candidate.backdrop
                and attrs(e).get("model") == candidate.model
                and attrs(e).get("backdrop") == candidate.backdrop
            ],
        ),
        (
            "C",
            "MODEL_LEVEL",
            "MEDIUM",
            [e for e in collection if candidate.model and attrs(e).get("model") == candidate.model],
        ),
        (
            "D",
            "BACKDROP_LEVEL",
            "LOW",
            [
                e
                for e in collection
                if candidate.backdrop and attrs(e).get("backdrop") == candidate.backdrop
            ],
        ),
        ("E", "COLLECTION_LEVEL", "LOW", collection),
    ]
    for tier, name, quality, rows in tiers:
        if len({e.asset for e in rows}) >= policy.minimum_comparables:
            prices = [e.price for e in rows if e.price is not None]
            return rows, {
                "comparable_tier": name,
                "tier": tier,
                "comparable_count": len(rows),
                "unique_comparable_assets": len({e.asset for e in rows}),
                "latest_comparable_sale_age": (
                    cutoff - max(e.event_at for e in rows)
                ).total_seconds(),
                "provider_sale_price_distribution": distribution(prices),
                "dispersion": {"method": "MAD", "value": distribution(prices)["mad"]},
                "sample_size": len(rows),
                "coverage": "BOUNDED_OBSERVED_PROVIDER_SOLD_PARTIAL",
                "evidence_quality": quality,
                "fallback_reason": None
                if tier == "A"
                else "INSUFFICIENT_HIGHER_TIER_DISTINCT_COMPARABLES",
                "window_seconds": policy.comparable_window_seconds,
                "basis": "PROVIDER_SOLD_NOT_CONFIRMED_EXECUTION",
                "execution_confirmed": False,
            }
    return [], {
        "comparable_tier": "UNAVAILABLE",
        "tier": None,
        "evidence_quality": "INSUFFICIENT",
        "comparable_count": 0,
        "unique_comparable_assets": 0,
        "coverage": "UNKNOWN",
        "sample_size": 0,
        "fallback_reason": "INSUFFICIENT_ANY_COMPARABLE_EVIDENCE",
    }


def decide(
    candidate: Candidate,
    events: tuple[Event, ...],
    cutoff: datetime,
    policy: DecisionPolicy,
    *,
    buy_side_verified: bool | None = None,
    competition_checked: bool | None = None,
    fee_fields_verified: bool | None = None,
    concentration_checked: bool | None = None,
) -> Decision:
    """Fail closed at the first unmet stage; never make absent data a negative sale."""
    view = project(
        events,
        candidate.collection,
        candidate.currency,
        cutoff,
        minimum_sample=policy.minimum_comparables,
    )
    funnel: list[tuple[str, str]] = [("DISCOVERED", "PASS")]
    reference, discount = None, None
    evidence: tuple[str, ...] = ()
    comparable_context: dict[str, Any] = {}

    def finish(reason: str | None) -> Decision:
        return Decision(
            VERSION,
            cutoff,
            candidate.collection,
            candidate.asset,
            "SKIP" if reason else "LIQUID_WATCH",
            (reason,) if reason else (),
            tuple(funnel),
            evidence,
            reference,
            discount,
            policy.calibration_id,
            context=tuple(comparable_context.items()),
        )

    def gate(stage: str, passed: bool | None) -> bool:
        funnel.append((stage, "PASS" if passed else "UNKNOWN" if passed is None else "REJECT"))
        return passed is True

    if not gate("GETGEMS_IDENTITY_VALID", bool(candidate.collection and candidate.asset)):
        return finish("GETGEMS_NATIVE_IDENTITY_UNKNOWN")
    known = max(candidate.observed_at, candidate.ingested_at)
    fresh = (
        known <= cutoff
        and 0 <= (cutoff - candidate.observed_at).total_seconds() <= policy.stale_seconds
    )
    if not gate("FRESH_CURRENT_LISTING", fresh):
        return finish("STALE_OR_FUTURE_LISTING")
    hourly = view["windows"]["1h"]
    if not gate(
        "COLLECTION_LIQUIDITY",
        hourly["sales_count"] >= policy.minimum_hourly_sales and hourly["status"] == "AVAILABLE",
    ):
        return finish("INSUFFICIENT_COLLECTION_LIQUIDITY")
    rows, comparable_context = select_comparables(candidate, events, cutoff, policy)
    evidence = tuple(e.evidence_id for e in rows)
    if not gate("PROVIDER_SALE_COMPARABLES", bool(rows)):
        return finish("INSUFFICIENT_ANY_COMPARABLE_EVIDENCE")
    for stage, value, reason in (
        ("BUY_SIDE_DEMAND", buy_side_verified, "BUY_SIDE_DEMAND_UNKNOWN"),
        (
            "PRICE_TREND",
            None if view["price_trend"] == "UNKNOWN" else view["price_trend"] != "FALLING",
            "FALLING_OR_UNKNOWN_PRICE_TREND",
        ),
        ("ACTIVE_COMPETITION", competition_checked, "COMPETITION_UNKNOWN"),
        ("FEE_ECONOMICS", fee_fields_verified, "FEE_ECONOMICS_UNKNOWN"),
        ("CONCENTRATION_RISK", concentration_checked, "CONCENTRATION_RISK_UNKNOWN"),
    ):
        if not gate(stage, value):
            return finish(reason)
    reference = median([e.price for e in rows if e.price is not None])
    discount = (reference - candidate.ask) / reference
    tier = comparable_context["comparable_tier"]
    comparable_context["price_guard_cohort"] = policy.discount_cohort
    comparable_context["price_guard_minimum_discount"] = policy.minimum_discount
    if policy.discount_cohort == "COLLECTION_LEVEL":
        # Conservative dual reference: the original collection guard must still pass,
        # even when a more specific tier is available. No tier-specific fit is claimed.
        collection_rows = [
            e
            for e in latest(events, cutoff)
            if e.kind == "history_sold"
            and e.collection == candidate.collection
            and e.currency == candidate.currency
            and e.asset != candidate.asset
            and e.price is not None
            and e.price.is_finite()
            and e.price > 0
            and cutoff - timedelta(seconds=policy.comparable_window_seconds) < e.event_at
        ]
        collection_reference = median([e.price for e in collection_rows if e.price is not None])
        collection_discount = (collection_reference - candidate.ask) / collection_reference
        comparable_context["policy_reference"] = collection_reference
        comparable_context["policy_discount"] = collection_discount
        comparable_context["guard_application"] = "COLLECTION_GUARD_AND_SELECTED_TIER_GUARD"
        if not gate("CALIBRATION_COHORT_COMPATIBLE", True):
            return finish("COHORT_CALIBRATION_INCOMPATIBLE")
        if not gate("COLLECTION_PRICE_DISCOUNT", collection_discount >= policy.minimum_discount):
            return finish("DISCOUNT_BELOW_CALIBRATED_COLLECTION_THRESHOLD")
    elif not gate("CALIBRATION_COHORT_COMPATIBLE", tier == policy.discount_cohort):
        return finish("COHORT_CALIBRATION_INCOMPATIBLE")
    if not gate(
        "PRICE_DISCOUNT",
        candidate.ask.is_finite() and candidate.ask > 0 and discount >= policy.minimum_discount,
    ):
        return finish("DISCOUNT_BELOW_CALIBRATED_THRESHOLD")
    return finish(None)
