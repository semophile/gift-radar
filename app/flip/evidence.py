"""Separate comparable tiers and evidence classes; no pooled fake sales labels."""

import math
from collections import Counter
from datetime import datetime
from decimal import Decimal
from statistics import median
from typing import Any

from app.flip.models import FlipPolicy, SaleFact

D = Decimal


def known_facts(facts: tuple[SaleFact, ...], at: datetime) -> list[SaleFact]:
    unique: dict[tuple[str, str], SaleFact] = {}
    for fact in sorted(facts, key=lambda f: (f.ingested_at, f.observed_at, f.evidence_id)):
        if fact.available(at):
            # A later identity/attribute proof must not enter even the manifest at T.
            updates: dict[str, Any] = {}
            if fact.identity_known_at is None or fact.identity_known_at > at:
                updates.update(gift_id=None, identity_known_at=None)
            if fact.attributes_known_at is None or fact.attributes_known_at > at:
                updates.update(attributes={}, attributes_known_at=None)
            unique[(fact.source, fact.logical_id)] = fact.model_copy(update=updates)
    return list(unique.values())


def wash_risk(facts: tuple[SaleFact, ...], gift_id: str, at: datetime) -> dict:
    known = [f for f in known_facts(facts, at) if f.gift_id == gift_id]
    transfers = sorted(
        (
            f
            for f in known
            if f.evidence_type in ("transfer", "execution")
            and f.seller_fingerprint
            and f.buyer_fingerprint
        ),
        key=lambda f: (f.event_at, f.logical_id),
    )
    reasons = []
    pairs = Counter((f.seller_fingerprint, f.buyer_fingerprint) for f in transfers)
    if pairs and max(pairs.values()) >= 3:
        reasons.append("REPEATED_COUNTERPARTY")
    if any(
        a.seller_fingerprint == b.buyer_fingerprint and a.buyer_fingerprint == b.seller_fingerprint
        for i, a in enumerate(transfers)
        for b in transfers[i + 1 :]
    ):
        reasons.append("OWNERSHIP_LOOP")
    if any(
        (b.event_at - a.event_at).total_seconds() < 3600
        for a, b in zip(transfers, transfers[1:], strict=False)
    ):
        reasons.append("RAPID_RECURRENCE")
    return {
        "version": "counterparty-quality-flags-v1",
        "status": "PARTIAL",
        "risk_score": D(len(reasons)) / 3 if len(transfers) >= 2 else None,
        "basis": "fraction_of_three_observed_risk_flags_not_fraud_probability",
        "reasons": reasons or (["COUNTERPARTY_HISTORY_INSUFFICIENT"] if len(transfers) < 2 else []),
        "eligible_counterparty_events": len(transfers),
        "confidence": None,
        "accusation": False,
    }


def weighted_quantile(rows: list[tuple[Decimal, Decimal]], p: Decimal) -> Decimal | None:
    rows = sorted((value, weight) for value, weight in rows if weight > 0)
    if not rows:
        return None
    total = sum((weight for _, weight in rows), D(0))
    running = D(0)
    for value, weight in rows:
        running += weight
        if running >= total * p:
            return value
    return rows[-1][0]


def similarity_tier(target: dict[str, str], attrs: dict[str, str]):
    matched = {k for k, v in target.items() if attrs.get(k) == v}
    if {"model", "backdrop"} <= matched:
        return "A", D(1)
    if "model" in matched:
        return "B", D("0.75")
    if matched:
        return "C", D("0.5")
    return "E", D("0.25")


def comparable_sales(
    facts: tuple[SaleFact, ...],
    target_gift: str,
    target_attrs: dict[str, str],
    currency: str,
    at: datetime,
    policy: FlipPolicy,
    *,
    collection_id: str | None = None,
    visual_similarities: dict[str, float] | None = None,
) -> dict:
    candidates = []
    available = known_facts(facts, at)
    by_gift: dict[str | None, list[SaleFact]] = {}
    for f in available:
        by_gift.setdefault(f.gift_id, []).append(f)
    risk_cache: dict[str, dict] = {}
    for f in available:
        if collection_id is not None and f.collection_id != collection_id:
            continue
        if f.gift_id is None or f.gift_id == target_gift or f.identity_known_at is None:
            continue
        age = (at - f.event_at).total_seconds()
        if f.identity_known_at > at or not 0 <= age <= policy.lookback_days * 86400:
            continue
        if f.currency != currency or f.price is None:
            continue
        if f.evidence_type not in ("provider_claim", "execution"):
            continue
        attrs = f.attributes if f.attributes_known_at and f.attributes_known_at <= at else {}
        tier, similarity = similarity_tier(target_attrs, attrs)
        if tier == "E" and visual_similarities and f.gift_id in visual_similarities:
            tier = "D"
            similarity = D(str(max(0, min(1, visual_similarities[f.gift_id]))))
        if f.gift_id not in risk_cache:
            risk_cache[f.gift_id] = wash_risk(tuple(by_gift[f.gift_id]), f.gift_id, at)
        risk = risk_cache[f.gift_id]
        risk_score = risk["risk_score"]
        recency = D(str(math.exp(-math.log(2) * age / (policy.half_life_days * 86400))))
        weight = similarity * recency
        # Unknown wash history is kept explicitly unknown, never declared low risk.
        if risk_score is not None:
            weight *= 1 - risk_score
        candidates.append(
            {
                "evidence_id": f.evidence_id,
                "logical_id": f.logical_id,
                "gift_id": f.gift_id,
                "source": f.source,
                "tier": tier,
                "evidence_type": f.evidence_type,
                "execution_price_verified": f.execution_price_verified,
                "price": f.price,
                "currency": currency,
                "weight": weight,
                "similarity_score": similarity,
                "recency_weight": recency,
                "known_at": max(f.observed_at, f.ingested_at, f.identity_known_at),
                "age_seconds": age,
                "wash_risk": risk,
                "suspicious_outlier": False,
            }
        )

    def summary(rows):
        values = [r["price"] for r in rows]
        if len(values) >= 3:
            center = median(values)
            mad = median(abs(v - center) for v in values)
            radius = max(mad * 6, center * D("0.5"), D("0.000000001"))
            for r in rows:
                r["suspicious_outlier"] = abs(r["price"] - center) > radius
        retained = [r for r in rows if not r["suspicious_outlier"] and r["weight"] > 0]
        weights = [(r["price"], r["weight"]) for r in retained]
        total = sum((w for _, w in weights), D(0))
        squares = sum((w * w for _, w in weights), D(0))
        center = weighted_quantile(weights, D("0.5"))
        return {
            "count": len(rows),
            "retained_count": len(retained),
            "unique_gifts": len({r["gift_id"] for r in retained}),
            "effective_count": total * total / squares if squares else D(0),
            "p25": weighted_quantile(weights, D("0.25")),
            "p50": center,
            "p75": weighted_quantile(weights, D("0.75")),
            "weighted_mad": weighted_quantile([(abs(v - center), w) for v, w in weights], D("0.5"))
            if center is not None
            else None,
            "outlier_count": sum(r["suspicious_outlier"] for r in rows),
        }

    groups = {}
    for evidence in ("verified_price", "provider_claim"):
        group = [
            r
            for r in candidates
            if (
                r["execution_price_verified"]
                if evidence == "verified_price"
                else r["evidence_type"] == "provider_claim"
            )
        ]
        tiers = {tier: summary([r for r in group if r["tier"] == tier]) for tier in "ABCDE"}
        primary = next(
            (
                t
                for t in "ABCDE"
                if tiers[t]["unique_gifts"] >= policy.analytics.minimum_comparables
            ),
            None,
        )
        groups[evidence] = {
            "tiers": tiers,
            "primary_tier": primary,
            "summary": tiers[primary] if primary else None,
            "status": "AVAILABLE" if primary else "INSUFFICIENT_HISTORY",
        }
    return {
        "version": policy.comparable_version,
        "half_life_days": policy.half_life_days,
        "groups": groups,
        "items": candidates,
        "provider_claims_are_not_verified_executions": True,
        "tier_weight_basis": "versioned_metadata_similarity_not_learned_desirability",
        "marketplace_relevance": "source_reported_separately_no_learned_affinity",
        "confidence": None,
    }
