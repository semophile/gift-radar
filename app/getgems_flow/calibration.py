"""Causal, descriptive calibration; proposals are frozen research, never profit estimates."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from hashlib import sha256
from typing import Any

from app.getgems_flow.metrics import (
    Candidate,
    DecisionPolicy,
    Event,
    distribution,
    latest,
    quantile,
)


@dataclass(frozen=True)
class HourCoverage:
    collection: str
    currency: str
    start: datetime
    observed_at: datetime
    ingested_at: datetime
    complete: bool
    evidence_id: str


@dataclass(frozen=True)
class OfferObservation:
    collection: str
    currency: str
    observed_at: datetime
    ingested_at: datetime
    evidence_id: str
    best_offer: Decimal | None
    verified_active: bool


def _known(*clocks: datetime, cutoff: datetime) -> bool:
    if cutoff.tzinfo is None or any(t.tzinfo is None for t in clocks):
        raise ValueError("aware_clocks_required")
    return max(clocks) <= cutoff


def calibrate(
    registry: tuple[str, ...],
    events: tuple[Event, ...],
    quotes: tuple[Candidate, ...],
    coverage: tuple[HourCoverage, ...],
    offers: tuple[OfferObservation, ...],
    *,
    start: datetime,
    cutoff: datetime,
    currency: str = "TON",
    minimum_closed_bins: int = 24,
    minimum_distinct_assets: int = 10,
) -> dict[str, Any]:
    """Only certified closed hours yield sales/hour, including genuine observed zeros.

    Minimum sample sizes are explicit research design choices, NOT fitted facts.
    Quantile guards are descriptive proposals pending chronological validation.
    Missing coverage is UNKNOWN, not zero activity. Inventory always observed-only.
    """
    if start.tzinfo is None or cutoff.tzinfo is None or start >= cutoff:
        raise ValueError("invalid_calibration_window")
    if minimum_closed_bins < 2 or minimum_distinct_assets < 2:
        raise ValueError("multiple_bins_and_assets_required")
    if len(set(registry)) != len(registry):
        raise ValueError("duplicate_registry_identity")
    selected = latest(events, cutoff, limit=max(10000, len(events)))
    result: dict[str, Any] = {}
    evidence: set[str] = set()
    for collection in sorted(registry):
        sales = [
            e
            for e in selected
            if e.collection == collection
            and e.currency == currency
            and e.kind == "history_sold"
            and start <= e.event_at < cutoff
        ]
        evidence.update(e.evidence_id for e in sales)
        bins: dict[datetime, HourCoverage] = {}
        for row in coverage:
            if row.collection != collection or row.currency != currency:
                continue
            if not _known(row.start, row.observed_at, row.ingested_at, cutoff=cutoff):
                continue
            if (
                row.observed_at > row.ingested_at
                or row.start < start
                or row.start + timedelta(hours=1) > cutoff
            ):
                continue
            if row.start.minute or row.start.second or row.start.microsecond:
                raise ValueError("coverage_requires_utc_aligned_hours")
            old = bins.get(row.start)
            if old is None or (row.ingested_at, row.observed_at, row.evidence_id) > (
                old.ingested_at,
                old.observed_at,
                old.evidence_id,
            ):
                bins[row.start] = row
        closed = [
            r for r in bins.values() if r.complete and r.observed_at >= r.start + timedelta(hours=1)
        ]
        evidence.update(r.evidence_id for r in bins.values())
        counts = [
            Decimal(sum(r.start <= e.event_at < r.start + timedelta(hours=1) for e in sales))
            for r in closed
        ]
        covered_sales = [
            e
            for e in sales
            if any(r.start <= e.event_at < r.start + timedelta(hours=1) for r in closed)
        ]
        times = sorted(e.event_at for e in covered_sales)
        # Do not span unobserved gaps: consecutive sales require full hourly coverage.
        intervals = []
        for a, b in zip(times, times[1:], strict=False):
            hour = a.replace(minute=0, second=0, microsecond=0)
            contiguous = True
            while hour <= b.replace(minute=0, second=0, microsecond=0):
                if hour not in {r.start for r in closed}:
                    contiguous = False
                    break
                hour += timedelta(hours=1)
            if contiguous:
                intervals.append(Decimal(str((b - a).total_seconds())))
        priced = [e for e in sales if e.price is not None]
        distinct = len({e.asset for e in priced})
        known_buyers = [e.buyer_key for e in sales if e.buyer_key is not None]
        current: dict[str, Candidate] = {}
        for q in quotes:
            if q.collection != collection or q.currency != currency:
                continue
            if not _known(q.observed_at, q.ingested_at, cutoff=cutoff) or q.observed_at < start:
                continue
            old_q = current.get(q.asset)
            if old_q is None or (q.ingested_at, q.observed_at, q.ask) > (
                old_q.ingested_at,
                old_q.observed_at,
                old_q.ask,
            ):
                current[q.asset] = q
        valid_offers = [
            o
            for o in offers
            if o.collection == collection
            and o.currency == currency
            and _known(o.observed_at, o.ingested_at, cutoff=cutoff)
            and start <= o.observed_at <= o.ingested_at
            and o.verified_active
            and o.best_offer is not None
            and o.best_offer.is_finite()
            and o.best_offer > 0
        ]
        evidence.update(o.evidence_id for o in valid_offers)
        best_ask = min((q.ask for q in current.values()), default=None)
        newest_offer = max(valid_offers, key=lambda o: (o.ingested_at, o.evidence_id), default=None)
        best_offer = newest_offer.best_offer if newest_offer else None
        median_price = quantile([e.price for e in priced if e.price is not None], Decimal("0.5"))
        discounts = (
            [(median_price - q.ask) / median_price for q in current.values()]
            if median_price
            else []
        )
        positive = [v for v in discounts if 0 <= v < 1]
        ages = [Decimal(str((cutoff - q.observed_at).total_seconds())) for q in current.values()]
        midpoint = start + (cutoff - start) / 2
        early = [e.price for e in priced if e.event_at < midpoint and e.price is not None]
        late = [e.price for e in priced if e.event_at >= midpoint and e.price is not None]
        trend = None
        if len(early) >= 2 and len(late) >= 2:
            first, last = quantile(early, Decimal("0.5")), quantile(late, Decimal("0.5"))
            if first and last:
                trend = (last - first) / first
        reasons = []
        if len(closed) < minimum_closed_bins:
            reasons.append("INSUFFICIENT_CERTIFIED_CLOSED_HOURS")
        if distinct < minimum_distinct_assets:
            reasons.append("INSUFFICIENT_DISTINCT_PRICED_NFTS")
        if len(positive) < minimum_distinct_assets:
            reasons.append("INSUFFICIENT_CURRENT_DISCOUNT_COHORT")
        if not valid_offers:
            reasons.append("ACTIVE_OFFER_CONTEXT_UNKNOWN")
        if len(known_buyers) != len(sales) or not known_buyers:
            reasons.append("BUYER_DIVERSITY_PARTIALLY_UNKNOWN")
        hourly_guard = quantile(counts, Decimal("0.25"))
        if hourly_guard is not None and hourly_guard < 2:
            reasons.append("EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM")
        proposal = None
        if not reasons:
            discount = quantile(positive, Decimal("0.75"))
            age = quantile(ages, Decimal("0.90"))
            assert hourly_guard is not None and discount is not None and age is not None
            proposal = {
                "minimum_hourly_sales": int(hourly_guard.to_integral_value(rounding=ROUND_CEILING)),
                "minimum_comparables": minimum_distinct_assets,
                "minimum_discount": discount,
                "stale_seconds": max(1, int(age.to_integral_value(rounding=ROUND_CEILING))),
            }
        result[collection] = {
            "currency": currency,
            "status": "PROPOSED_REQUIRES_VALIDATION" if proposal else "INSUFFICIENT_HISTORY",
            "reasons": reasons,
            "certified_closed_hours": len(closed),
            "coverage_state": "OBSERVED_CERTIFIED_HOURS" if closed else "UNKNOWN",
            "sales_per_certified_hour": distribution(counts),
            "inter_sale_seconds": distribution(intervals),
            "observed_provider_sold": len(sales),
            "sold_comparables": distinct,
            "observed_priced_volume": sum(
                (e.price for e in priced if e.price is not None), Decimal(0)
            ),
            "volume_complete": (
                len(priced) == len(sales)
                and bool(closed)
                and sum(3600 for _ in closed) == (cutoff - start).total_seconds()
            ),
            "buyer_known_events": len(known_buyers),
            "buyer_unknown_events": len(sales) - len(known_buyers),
            "buyer_diversity_known": len(set(known_buyers)) if known_buyers else None,
            "price_distribution": distribution([e.price for e in priced if e.price is not None]),
            "discount_distribution": distribution(discounts),
            "offer_ask_spread": (best_ask - best_offer) / best_ask
            if best_ask and best_offer
            else None,
            "offer_ask_observation_clocks": {
                "ask": min((q.observed_at.isoformat() for q in current.values()), default=None),
                "offer": newest_offer.observed_at.isoformat() if newest_offer else None,
            },
            "observed_inventory": len(current) if current else None,
            "inventory_complete": False,
            "median_price_trend": trend,
            "proposal": proposal,
        }
    artifact: dict[str, Any] = {
        "version": "getgems-empirical-calibration-v1",
        "window_start": start.isoformat(),
        "observations_cutoff": cutoff.isoformat(),
        "registry_size": len(registry),
        "currency": currency,
        "collections": result,
        "evidence_ids": sorted(evidence),
        "quote_evidence": sorted(
            (
                q.collection,
                q.asset,
                q.observed_at.isoformat(),
                q.ingested_at.isoformat(),
                str(q.ask),
            )
            for q in quotes
            if q.collection in registry
            and q.currency == currency
            and start <= q.observed_at <= q.ingested_at <= cutoff
        ),
        "design_requirements": {
            "minimum_closed_bins": minimum_closed_bins,
            "minimum_distinct_assets": minimum_distinct_assets,
            "quantile_rules": (
                "sales_p25_discount_p75_age_p90; sample minimum is explicit design, not fitted"
            ),
        },
        "basis": "PROVIDER_SOLD_NOT_CONFIRMED_EXECUTION",
        "edge_tested": False,
        "validation": "CHRONOLOGICALLY_LATER_WINDOW_REQUIRED",
        "freshness_guard_basis": "observed_quote_age_p90_not_validated_market_freshness",
        "selection_outcomes_used": False,
        "ranks": [],
    }
    ranked = sorted(
        (
            c
            for c in result
            if result[c]["observed_provider_sold"] or result[c]["certified_closed_hours"]
        ),
        key=lambda c: (-result[c]["observed_provider_sold"], c),
    )
    artifact["ranks"] = [
        {"collection": c, "observed_sales_rank": i + 1} for i, c in enumerate(ranked)
    ]
    artifact["calibration_id"] = sha256(
        json.dumps(artifact, sort_keys=True, default=str).encode()
    ).hexdigest()
    return artifact


def policy_for(artifact: dict[str, Any], collection: str) -> DecisionPolicy | None:
    """Return frozen proposed guard values. Caller must separately authorize validation/use."""
    row = artifact["collections"].get(collection)
    if not row or not row["proposal"]:
        return None
    return DecisionPolicy(calibration_id=artifact["calibration_id"], **row["proposal"])
