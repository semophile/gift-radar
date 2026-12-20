"""One frozen decision combines existing robust analytics and separated evidence."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.analytics.engine import View, price
from app.analytics.models import Dataset
from app.analytics.robust import quantile
from app.flip.evidence import comparable_sales, known_facts, similarity_tier, wash_risk
from app.flip.features import serial_features, visual_neighbors
from app.flip.models import FlipPolicy, SaleFact, VisualFact
from app.simulation.models import Strategy
from app.simulation.signals import identity_conflicts, score

D = Decimal


def unavailable(reason="INSUFFICIENT_HISTORY") -> dict:
    return {"value": None, "status": reason, "confidence": None}


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def evaluate(
    data: Dataset,
    listing_id: str,
    at: datetime,
    *,
    facts: tuple[SaleFact, ...] = (),
    visuals: tuple[VisualFact, ...] = (),
    policy: FlipPolicy | None = None,
) -> dict[str, Any]:
    policy = policy or FlipPolicy()
    data = data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"identity_verified": False, "identity_verified_at": None})
                if q.identity_verified_at is not None and q.identity_verified_at > at
                else q
                for q in data.quotes
            )
        }
    )
    original = next(
        (
            q
            for q in data.quotes
            if q.listing_id == listing_id and max(q.observed_at, q.ingested_at) <= at
        ),
        None,
    )
    if original is None:
        raise LookupError("listing_not_known_at_cutoff")
    view = View(data, original.collection_id, original.currency, at, policy=policy.analytics)
    target = next((q for q in view.quotes if q.listing_id == listing_id), None)
    if target is None:
        raise LookupError("listing_not_observed_listed_at_cutoff")
    attributes = {k: v.name for k, v in view.attrs[target.listing_id].items()}
    comp = view.comparable(listing_id)
    conflicts = identity_conflicts(view)
    rank = score(view, target, comp, Strategy().signals, conflicts)
    visual_at = {
        v.gift_id: v
        for v in sorted(visuals, key=lambda v: (v.ingested_at, v.observed_at))
        if max(v.observed_at, v.ingested_at) <= at
    }
    target_visual = visual_at.get(target.gift_id)
    similarities = (
        {
            r["gift_id"]: r["cosine_similarity"]
            for r in visual_neighbors(target_visual, tuple(visual_at.values()), at)
        }
        if target_visual
        else {}
    )
    sales = comparable_sales(
        facts,
        target.gift_id,
        attributes,
        target.currency,
        at,
        policy,
        collection_id=target.collection_id,
        visual_similarities=similarities,
    )
    competitors = []
    for q in view.fresh:
        if q.gift_id == target.gift_id or not view.verified(q) or q.gift_id in conflicts:
            continue
        if (
            abs((q.observed_at - target.observed_at).total_seconds())
            > policy.analytics.max_source_skew_seconds
        ):
            continue
        tier, similarity = similarity_tier(
            attributes, {k: v.name for k, v in view.attrs[q.listing_id].items()}
        )
        if tier in ("A", "B"):
            competitors.append(
                {
                    "gift_id": q.gift_id,
                    "listing_id": q.listing_id,
                    "source": q.source,
                    "ask": price(q),
                    "tier": tier,
                    "similarity": similarity,
                    "observed_at": q.observed_at,
                    "ingested_at": q.ingested_at,
                }
            )
    cheaper = [c for c in competitors if c["ask"] < price(target)]
    dearer = [c for c in competitors if c["ask"] > price(target)]
    cheaper_exact = [c for c in cheaper if c["tier"] == "A"]
    risk = wash_risk(facts, target.gift_id, at)
    evidence = known_facts(facts, at)
    source_counts: dict[str, dict[str, int]] = {}
    for f in evidence:
        if f.identity_known_at is None or f.identity_known_at > at:
            continue
        counts = source_counts.setdefault(
            f.source, {"provider_claims": 0, "executions": 0, "verified_prices": 0, "transfers": 0}
        )
        field = {
            "provider_claim": "provider_claims",
            "execution": "executions",
            "transfer": "transfers",
        }.get(f.evidence_type)
        if field:
            counts[field] += 1
        counts["verified_prices"] += int(f.execution_price_verified)
    sale_summary = sales["groups"]["verified_price"]["summary"]
    fair = {
        "low": sale_summary["p25"] if sale_summary else None,
        "median": sale_summary["p50"] if sale_summary else None,
        "high": sale_summary["p75"] if sale_summary else None,
        "status": "AVAILABLE" if sale_summary else "INSUFFICIENT_HISTORY",
        "basis": "verified_execution_price_comparables_only",
        "confidence": None,
    }
    asks = [D(c.ask.value) for c in comp.comparables if c.ask.value is not None]
    reference = comp.estimate_ask_proxy.value
    gross = reference - price(target) if reference is not None else None
    hypothetical_costs = None
    if (
        reference is not None
        and policy.hypothetical_fee_fraction is not None
        and policy.hypothetical_flat_cost is not None
    ):
        hypothetical_costs = (reference + price(target)) * policy.hypothetical_fee_fraction
        hypothetical_costs += policy.hypothetical_flat_cost
    economics = {
        "version": policy.fee_policy_version,
        "currency": target.currency,
        "gross_ask_proxy_edge": gross,
        "actual_fees": None,
        "actual_net_edge": None,
        "hypothetical_fee_fraction": policy.hypothetical_fee_fraction,
        "hypothetical_flat_cost": policy.hypothetical_flat_cost,
        "hypothetical_costs": hypothetical_costs,
        "hypothetical_net_ask_edge": gross - hypothetical_costs
        if gross is not None and hypothetical_costs is not None
        else None,
        "FX": "UNAVAILABLE",
        "not_profit": True,
    }
    exits = {
        name: {
            "ask_proxy_target": quantile(asks, p) if asks else None,
            "basis": "observed_comparable_ask_quantile_hypothesis_not_exit_forecast",
            "expected_hold_seconds": None,
            "actual_net_margin": None,
            "confidence": None,
        }
        for name, p in (("quick", D("0.25")), ("normal", D("0.5")), ("aggressive", D("0.75")))
    }
    known_visuals = {
        v.gift_id: v
        for v in sorted(visuals, key=lambda v: v.ingested_at)
        if max(v.observed_at, v.ingested_at) <= at
    }
    visual = known_visuals.get(target.gift_id)
    visual_report = {
        "status": "DESCRIPTIVE_ONLY" if visual else "NOT_RESOLVED_AT_CUTOFF",
        "IMAGE_RESOLUTION": "RESOLVED" if visual else "NOT_RESOLVED_AT_CUTOFF",
        "VISUAL_FEATURE_EXTRACTION": "AVAILABLE" if visual else "PENDING_IMAGE_RESOLUTION",
        "MARKET_LEARNED_AESTHETIC_PREMIUM": "INSUFFICIENT_HISTORY",
        "feature_version": visual.feature_version if visual else "rgb-hsv-histogram-v1",
        "features": visual.features if visual else None,
        "embedding_model": visual.embedding_model if visual else None,
        "embedding_version": visual.embedding_version if visual else None,
        "neighbors": visual_neighbors(visual, tuple(known_visuals.values()), at) if visual else [],
        "desirability_score": None,
        "estimated_aesthetic_premium": None,
        "premium_status": "INSUFFICIENT_HISTORY",
        "confidence": None,
    }
    tests = [
        (
            "IDENTITY_ELIGIBLE",
            view.verified(target) and target.gift_id not in conflicts,
            "IDENTITY_INSUFFICIENT_OR_CONFLICT",
        ),
        ("FRESH", not view.stale(target), "QUOTE_STALE"),
        ("OUTLIER_SCREENED", target.listing_id not in view.outlier_ids, "SUSPICIOUS_ASK_OUTLIER"),
        ("COMPARABLES_AVAILABLE", reference is not None, "COMPARABLES_INSUFFICIENT"),
        ("COMPETITION_CHECKED", not cheaper_exact, "CHEAPER_NEAR_IDENTICAL_ASK_OBSERVED"),
        ("LIQUIDITY_CHECKED", None, "LIQUIDITY_UNAVAILABLE"),
        (
            "WASH_RISK_CHECKED",
            None if risk["risk_score"] is None else risk["risk_score"] < D(2) / 3,
            "WASH_RISK_HIGH_OR_UNKNOWN",
        ),
        ("ECONOMICS_AVAILABLE", hypothetical_costs is not None, "ECONOMICS_UNAVAILABLE"),
        (
            "SCORE_DECISION",
            rank.value is not None
            and rank.value >= Strategy().minimum_opportunity_score
            and comp.discount_fraction_proxy.value is not None
            and comp.discount_fraction_proxy.value >= policy.analytics.anomaly_discount_fraction,
            "OPPORTUNITY_PROXY_BELOW_EXISTING_THRESHOLDS",
        ),
    ]
    funnel = [{"stage": "DISCOVERED", "reached": True, "result": "pass", "reason": None}]
    reached, reasons = True, []
    for stage, passed, reason in tests:
        funnel.append(
            {
                "stage": stage,
                "reached": reached,
                "result": "not_reached"
                if not reached
                else "pass"
                if passed
                else "unknown"
                if passed is None
                else "reject",
                "reason": reason if reached and not passed else None,
            }
        )
        if reached and not passed:
            reasons.append(reason)
            reached = False
    funnel.append(
        {
            "stage": "PAPER_ENTRY" if reached else "REJECTED",
            "reached": True,
            "result": "confirmation_required" if reached else "recorded",
            "reason": None,
        }
    )
    # Research WATCH describes observed asks; execution still requires every gate.
    research_tests = tests[:5] + [
        (
            "KNOWN_WASH_RISK",
            risk["risk_score"] is None or risk["risk_score"] < D(2) / 3,
            "WASH_RISK_HIGH",
        ),
        (
            "REFERENCE_CONFIDENCE",
            comp.estimate_ask_proxy.confidence.score >= policy.analytics.anomaly_min_confidence,
            "COMPARABLE_CONFIDENCE_INSUFFICIENT",
        ),
        tests[-1],
    ]
    research_reasons = [reason for _, passed, reason in research_tests if not passed]
    execution_blockers = [reason for _, passed, reason in tests if not passed]
    research_funnel = [{"stage": "DISCOVERED", "reached": True, "result": "pass"}]
    research_reached = True
    for stage, passed, reason in research_tests:
        research_funnel.append(
            {
                "stage": stage,
                "reached": research_reached,
                "result": "not_reached" if not research_reached else "pass" if passed else "reject",
                "reason": reason if research_reached and not passed else None,
            }
        )
        research_reached = research_reached and bool(passed)
    research_funnel.append(
        {
            "stage": "WATCH_ELIGIBLE" if research_reached else "REJECTED",
            "reached": True,
            "result": "research_only" if research_reached else "recorded",
        }
    )
    versions = {
        "flip": policy.version,
        "serial": "serial-patterns-v1",
        "visual": visual_report["feature_version"],
        "comparables": policy.comparable_version,
        "wash": risk["version"],
        "fees": policy.fee_policy_version,
        "liquidity": "coverage-separated-counts-v1",
        "affinity": "source-evidence-counts-v1",
    }
    return {
        "id": str(
            uuid5(
                NAMESPACE_URL,
                f"flip:{listing_id}:{at.isoformat()}:{fingerprint(policy.model_dump(mode='json'))}",
            )
        ),
        "listing_id": listing_id,
        "gift_id": target.gift_id,
        "number": target.number,
        "collection_id": target.collection_id,
        "market": target.source,
        "ask": price(target),
        "currency": target.currency,
        "knowledge_cutoff": at,
        "observed_at": target.observed_at,
        "ingested_at": target.ingested_at,
        "versions": versions,
        "policy": policy.model_dump(mode="json"),
        "dataset_digest": fingerprint(
            {
                "quotes": [q.model_dump(mode="json") for q in view.quotes],
                "attributes": {
                    k: {a: v.model_dump() for a, v in attrs.items()}
                    for k, attrs in sorted(view.attrs.items())
                },
                "sale_evidence": [f.model_dump(mode="json") for f in evidence],
                "visuals": [v.model_dump(mode="json") for v in known_visuals.values()],
            }
        ),
        "rarity": {
            "score": None,
            "attributes": {k: v.model_dump() for k, v in view.attrs[listing_id].items()},
            "basis": "rarity_metadata_is_separate_from_desirability",
        },
        "serial": serial_features(target.number),
        "visual": visual_report,
        "combination": {
            "ask_premium_ratio_proxy": comp.attribute_premium_ratio_proxy.model_dump(mode="json"),
            "observed_execution_premium": None,
            "status": "INSUFFICIENT_HISTORY",
        },
        "comparables": sales,
        "ask_comparables": comp.model_dump(mode="json"),
        "competition": {
            "active_similar_count": len(competitors),
            "cheaper_comparable_count": len(cheaper),
            "cheaper_exact_count": len(cheaper_exact),
            "nearest_cheaper_ask": max((c["ask"] for c in cheaper), default=None),
            "nearest_more_expensive_ask": min((c["ask"] for c in dearer), default=None),
            "items": competitors,
            "partial_coverage": True,
            "basis": "fresh_observed_asks_not_guaranteed_executable_inventory",
            "undercut_risk": "OBSERVED_CHEAPER" if cheaper_exact else "UNKNOWN",
        },
        "liquidity": {
            "score": None,
            "status": "INSUFFICIENT_HISTORY",
            "by_market": source_counts,
            "complete_transaction_history": False,
        },
        "marketplace_affinity": {
            "best_exit_market": None,
            "scores": None,
            "by_market_evidence": source_counts,
            "status": "INSUFFICIENT_HISTORY",
            "confidence": None,
        },
        "trend": unavailable(),
        "manipulation": risk,
        "fair_value": fair,
        "exits": exits,
        "economics": economics,
        "opportunity": {
            "score": rank.model_dump(mode="json"),
            "decision": "SKIP" if research_reasons else "WATCH",
            "reasons": research_reasons or ["BELOW_COMPARABLES"],
            "basis": "observed_comparable_ask_research_only",
            "risks": [
                "PARTIAL_OBSERVABLE_MARKET",
                "ASKS_NOT_EXECUTABLE_SALES",
                "NO_VALIDATED_LIQUIDITY_OR_ECONOMICS",
            ],
            "confidence": comp.estimate_ask_proxy.confidence.model_dump(mode="json"),
        },
        "execution_eligibility": {
            "eligible": False,
            "blockers": execution_blockers,
            "basis": "independent_execution_gates_real_trading_disabled",
        },
        "funnel": research_funnel,
        "execution_funnel": funnel,
        "paper_entry_created": False,
        "trading_enabled": False,
        "future_outcome": None,
    }
