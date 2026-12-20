"""Signals use a View at T only. No adapters, exchange calls or profit probability."""

import hashlib
import json
from collections import defaultdict
from decimal import Decimal
from itertools import combinations
from statistics import median
from uuid import NAMESPACE_URL, uuid5

from app.analytics.engine import View, measured, numeric, price, unknown
from app.analytics.models import ComparableResult, QuoteFact
from app.simulation.models import (
    Evidence,
    Freshness,
    OpportunityScore,
    SignalBatch,
    SignalEvent,
    SignalKind,
    SignalPolicy,
)

D = Decimal


def evidence(view: View, quote: QuoteFact) -> Evidence:
    scan = next(
        (
            s
            for s in view.data.scans
            if s.run_id == quote.run_id
            and s.source == quote.source
            and s.collection_id == view.collection_id
            and s.currency in (view.currency, "NONE")
            and max(s.observed_at, s.ingested_at) <= view.at
        ),
        None,
    )
    return Evidence(
        source=quote.source,
        listing_id=quote.listing_id,
        source_listing_id=quote.source_listing_id,
        gift_id=quote.gift_id,
        number=quote.number,
        snapshot_id=quote.snapshot_id,
        run_id=quote.run_id,
        observed_at=quote.observed_at,
        ingested_at=quote.ingested_at,
        observed_price=price(quote),
        identity_verified=view.verified(quote),
        identity_verified_at=quote.identity_verified_at
        if quote.identity_verified_at is not None and quote.identity_verified_at <= view.at
        else None,
        scan_complete=scan.complete if scan else None,
        age_seconds=view.age(quote),
        suspicious_outlier=quote.listing_id in view.outlier_ids,
    )


def identity_conflicts(view: View) -> set[str]:
    groups: dict[str, list[QuoteFact]] = defaultdict(list)
    for quote in view.fresh:
        if view.verified(quote):
            groups[quote.gift_id].append(quote)
    conflicts = set()
    numbers: dict[int, set[str]] = defaultdict(set)
    for quote in view.fresh:
        if view.verified(quote):
            numbers[quote.number].add(quote.gift_id)
    for ids in numbers.values():
        if len(ids) > 1:
            conflicts.update(ids)
    for gift_id, quotes in groups.items():
        if len({q.number for q in quotes}) > 1:
            conflicts.add(gift_id)
        for kind in ("model", "backdrop", "symbol"):
            names = {
                view.attrs[q.listing_id][kind].name
                for q in quotes
                if kind in view.attrs[q.listing_id]
            }
            if len(names) > 1:
                conflicts.add(gift_id)
    return conflicts


def score(
    view: View, target: QuoteFact, comp: ComparableResult, policy: SignalPolicy, conflicts: set[str]
) -> OpportunityScore:
    unavailable = unknown("fraction", "same_gift_cross_market_agreement_unavailable")
    if (
        not view.verified(target)
        or target.gift_id in conflicts
        or comp.discount_fraction_proxy.value is None
    ):
        return OpportunityScore(
            value=None,
            factors={},
            agreement=unavailable,
            reasons=("verified_robust_comparables_required",),
        )
    peers = [
        q
        for q in view.fresh
        if q.gift_id == target.gift_id
        and q.source != target.source
        and view.verified(q)
        and q.listing_id not in view.outlier_ids
        and abs((q.observed_at - target.observed_at).total_seconds())
        <= view.policy.max_source_skew_seconds
    ]
    reasons = ["uncalibrated_rank_not_profit_probability"]
    agreement_factor = policy.unknown_agreement_penalty
    if len({q.source for q in peers}) >= 2:
        prices = [price(q) for q in peers]
        center = median(prices)
        if center > 0:
            agreement_factor = max(D(0), D(1) - (max(prices) - min(prices)) / center)
            unavailable = measured(
                agreement_factor,
                "fraction",
                "same_gift_reference_ask_agreement",
                view.confidence(peers),
            )
    if unavailable.value is None:
        reasons.append("unknown_agreement_penalty")
    matched = len(comp.comparables[0].matched_attributes) if comp.comparables else 0
    rarity = (
        D(1) if comp.rarity_matched_ask_proxy.value is not None else policy.unknown_rarity_penalty
    )
    if rarity < 1:
        reasons.append("unknown_rarity_penalty")
    factors = {
        "discount": min(
            D(1), max(D(0), numeric(comp.discount_fraction_proxy) / policy.discount_scale)
        ),
        "cross_market_agreement": agreement_factor,
        "attribute_comparability": D(matched) / 3 if matched else D("0.25"),
        "rarity_data_quality": rarity,
        "freshness": max(D(0), D(1) - view.age(target) / (2 * view.policy.stale_after_seconds)),
        "sample_size": min(D(len(comp.comparables)) / view.policy.sample_target, D(1)),
        "source_skew": comp.discount_fraction_proxy.confidence.factors.get("alignment", D(0)),
        "partial_scan": comp.discount_fraction_proxy.confidence.factors.get("coverage", D(0)),
        "outlier_retention": D(len(comp.comparables)) / max(1, comp.comparable_count_raw),
        "target_outlier": D(0) if target.listing_id in view.outlier_ids else D(1),
    }
    value = D(100)
    for factor in factors.values():
        value *= factor
    return OpportunityScore(
        value=value, factors=factors, reasons=tuple(reasons), agreement=unavailable
    )


def generate(view: View, policy: SignalPolicy | None = None) -> SignalBatch:
    policy = policy or SignalPolicy()
    conflicts = identity_conflicts(view)
    items: list[SignalEvent] = []

    def emit(
        kind: SignalKind,
        source: str,
        reasons: tuple[str, ...],
        quote: QuoteFact | None = None,
        reference=None,
        discount=None,
        spread=None,
        confidence=None,
        opportunity=None,
        refs: tuple[QuoteFact, ...] = (),
    ):
        # Retain the target and disclose bounded reference provenance explicitly.
        facts = (quote, *refs) if quote else refs
        visible = (
            (quote, *refs[: policy.max_reference_evidence])
            if quote
            else refs[: policy.max_reference_evidence]
        )
        event = SignalEvent(
            id="",
            timestamp=view.at,
            kind=kind,
            source=source,
            collection_id=view.collection_id,
            currency=view.currency,
            gift_id=quote.gift_id if quote else None,
            listing_id=quote.listing_id if quote else None,
            source_listing_id=quote.source_listing_id if quote else None,
            number=quote.number if quote else None,
            observed_price=view.ask(quote).price
            if quote
            else unknown(view.currency, "no_observed_quote"),
            reference_price=reference or unknown(view.currency, "reference_unavailable"),
            discount_fraction=discount or unknown("fraction", "discount_unavailable"),
            spread_amount=spread or unknown(view.currency, "spread_unavailable"),
            confidence=confidence or view.confidence(list(facts)),
            opportunity_score=opportunity,
            reasons=reasons,
            freshness=Freshness(
                age_seconds=view.age(quote) if quote else None,
                stale=view.stale(quote) if quote else None,
                scan_complete=view.scans[source].complete if source in view.scans else None,
            ),
            evidence=tuple(evidence(view, q) for q in visible),
            evidence_available=len(facts),
            evidence_truncated=len(visible) < len(facts),
            policy_version=policy.version,
        )
        payload = {
            "event": event.model_dump(mode="json", exclude={"id"}),
            "analytics": view.policy.model_dump(mode="json"),
            "signal_policy": policy.model_dump(mode="json"),
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        items.append(event.model_copy(update={"id": str(uuid5(NAMESPACE_URL, digest))}))

    for source in view.sources if view.currency == "TON" else ("telegram",):
        observed = [q for q in view.quotes if q.source == source]
        fresh = [q for q in observed if not view.stale(q)]
        if not fresh:
            if observed:
                latest = max(observed, key=lambda q: (q.observed_at, q.ingested_at))
                emit("stale_source_warning", source, ("observations_exceed_ttl",), latest)
            else:
                emit("insufficient_data", source, ("source_missing_or_no_listings",))

    candidates = sorted(view.quotes, key=lambda q: (view.stale(q), price(q), q.listing_id))
    for quote in candidates[: view.policy.max_anomaly_candidates]:
        if not view.verified(quote) or quote.gift_id in conflicts:
            emit(
                "identity_mismatch",
                quote.source,
                ("conflicting_verified_identity_or_attributes",)
                if quote.gift_id in conflicts
                else ("identity_unverified_at_cutoff",),
                quote,
                refs=tuple(
                    q
                    for q in view.fresh
                    if q.listing_id != quote.listing_id
                    and (q.gift_id == quote.gift_id or q.number == quote.number)
                )
                if quote.gift_id in conflicts
                else (),
            )
            continue
        if view.stale(quote):
            continue
        if quote.listing_id in view.outlier_ids:
            annotation = next(o for o in view.screen.outliers if o.listing_id == quote.listing_id)
            emit(
                "suspicious_outlier",
                quote.source,
                annotation.reasons,
                quote,
                reference=view.metric(
                    [quote],
                    annotation.reference_median,
                    view.currency,
                    "robust_cohort_median_outlier_reference",
                ),
                refs=tuple(view.screen.inliers),
            )
            continue
        comp = view.comparable(quote.listing_id, excluded_gift_ids=conflicts)
        if comp.estimate_ask_proxy.value is None:
            emit(
                "insufficient_data",
                quote.source,
                (comp.estimate_ask_proxy.reason or "insufficient_robust_comparables",),
                quote,
            )
            continue
        if (
            comp.level == "collection"
            or comp.discount_fraction_proxy.value is None
            or numeric(comp.discount_fraction_proxy) < view.policy.anomaly_discount_fraction
            or comp.discount_fraction_proxy.confidence.score < view.policy.anomaly_min_confidence
        ):
            continue
        rank = score(view, quote, comp, policy, conflicts)
        if policy.minimum_agreement is not None and (
            rank.agreement.value is None or numeric(rank.agreement) < policy.minimum_agreement
        ):
            continue
        reference_ids = {(c.source, c.source_listing_id) for c in comp.comparables}
        refs = tuple(
            q
            for q in view.fresh
            if (q.source, q.source_listing_id) in reference_ids and q.gift_id != quote.gift_id
        )
        emit(
            "potentially_underpriced",
            quote.source,
            (
                "robust_comparable_ask_discount",
                "asks_not_realized_value",
                f"cohort_{comp.level}",
                *comp.discount_fraction_proxy.confidence.reasons,
            ),
            quote,
            reference=comp.estimate_ask_proxy,
            discount=comp.discount_fraction_proxy,
            confidence=comp.discount_fraction_proxy.confidence,
            opportunity=rank,
            refs=refs,
        )

    groups: dict[str, dict[str, QuoteFact]] = defaultdict(dict)
    for q in view.fresh:
        if not view.verified(q) or q.gift_id in conflicts or q.listing_id in view.outlier_ids:
            continue
        old = groups[q.gift_id].get(q.source)
        if old is None or (price(q), q.listing_id) < (price(old), old.listing_id):
            groups[q.gift_id][q.source] = q
    for gift in sorted(groups)[: view.policy.max_anomaly_candidates]:
        for left, right in combinations(view.sources, 2):
            a, b = groups[gift].get(left), groups[gift].get(right)
            if not a or not b or price(a) <= 0:
                continue
            if (
                abs((a.observed_at - b.observed_at).total_seconds())
                > view.policy.max_source_skew_seconds
            ):
                continue
            spread = price(b) - price(a)
            if abs(spread / price(a)) < policy.minimum_spread_fraction:
                continue
            quality = view.confidence([a, b])
            emit(
                "cross_market_spread",
                left,
                (
                    "same_verified_gift",
                    "ask_spread_not_arbitrage",
                    "fees_and_transfer_costs_unknown",
                ),
                a,
                reference=view.ask(b).price,
                discount=measured(
                    spread / price(a), "fraction", "right_minus_left_ask_relative", quality
                ),
                spread=measured(spread, view.currency, "right_minus_left_ask", quality),
                confidence=quality,
                refs=(b,),
            )
    items.sort(key=lambda s: (s.timestamp, s.kind, s.source, s.id))
    return SignalBatch(
        as_of=view.at,
        collection_id=view.collection_id,
        currency=view.currency,
        analytics_policy=view.policy,
        signal_policy=policy,
        items=tuple(items),
        candidates_available=len(candidates),
        candidates_checked=min(len(candidates), view.policy.max_anomaly_candidates),
        candidates_truncated=(
            len(candidates) > view.policy.max_anomaly_candidates
            or len(groups) > view.policy.max_anomaly_candidates
        ),
    )
