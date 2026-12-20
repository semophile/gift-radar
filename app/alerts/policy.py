"""Notification frequency only. Never changes an upstream decision or score."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation

from app.alerts.config import NotificationPolicy


def number(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def eligible(snapshot, policy: NotificationPolicy):
    decision = snapshot.get("opportunity", {}).get("decision")
    return decision == "STRONG_WATCH" or (
        decision == "WATCH" and policy.minimum_decision == "WATCH"
    )


def evidence_keys(snapshot):
    if "notification_evidence_keys" in snapshot:
        return {x for x in snapshot["notification_evidence_keys"] if x}
    return {
        i.get("logical_id", i.get("evidence_id"))
        for i in snapshot.get("comparables", {}).get("items", [])
        if i.get("logical_id") or i.get("evidence_id")
    }


def verified_prices(snapshot):
    summary = (
        snapshot.get("comparables", {}).get("groups", {}).get("verified_price", {}).get("summary")
    )
    return summary.get("unique_gifts", 0) if isinstance(summary, dict) else 0


def material_change(old, new, policy):
    reasons = []
    a, b = old.get("opportunity", {}), new.get("opportunity", {})
    if a.get("decision") == "WATCH" and b.get("decision") == "STRONG_WATCH":
        reasons.append("DECISION_UPGRADED")
    previous, current = number(old.get("ask")), number(new.get("ask"))
    if (
        old.get("currency") == new.get("currency")
        and previous is not None
        and previous > 0
        and current is not None
    ):
        if (previous - current) / previous >= policy.material_price_fraction:
            reasons.append("MATERIAL_OBSERVED_ASK_DECREASE")
    if len(evidence_keys(new) - evidence_keys(old)) >= policy.material_new_evidence:
        reasons.append("NEW_REPORTED_COMPARABLE_EVIDENCE")
    if verified_prices(new) - verified_prices(old) >= policy.material_verified_prices:
        reasons.append("NEW_VERIFIED_PRICE_EVIDENCE")
    earlier = number(old.get("competition", {}).get("cheaper_comparable_count"))
    later = number(new.get("competition", {}).get("cheaper_comparable_count"))
    if earlier is not None and later is not None and earlier >= policy.minimum_competition_count:
        if (earlier - later) / earlier >= policy.material_competition_fraction:
            reasons.append("OBSERVED_COMPETITION_COUNT_CHANGED_PARTIAL")
    if set(a.get("risks", [])) != set(b.get("risks", [])) or old.get("manipulation", {}).get(
        "reasons"
    ) != new.get("manipulation", {}).get("reasons"):
        reasons.append("RISK_EVIDENCE_CHANGED")
    return reasons


def signature(s):
    values = {
        "ask": s.get("ask"),
        "currency": s.get("currency"),
        "decision": s.get("opportunity", {}).get("decision"),
        "risk": s.get("opportunity", {}).get("risks"),
        "evidence": sorted(evidence_keys(s)),
        "competition": s.get("competition", {}).get("cheaper_comparable_count"),
        "versions": s.get("versions"),
    }
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def cooldown_result(old, new, previous_at: datetime, now: datetime, policy):
    change = material_change(old, new, policy)
    if change:
        return True, change
    if signature(old) == signature(new):
        return False, ["IDENTICAL_RESEARCH_STATE"]
    if (now - previous_at).total_seconds() < policy.cooldown_seconds:
        return False, ["COOLDOWN_ROUTINE_CHANGE"]
    return True, ["STATE_CHANGED_AFTER_COOLDOWN"]
