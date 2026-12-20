"""Causal comparable fallback, unchanged gates and explicit calibration cohort."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import pytest

from app.getgems_flow.metrics import decide, select_comparables
from tests.test_getgems_liquidity import AT, candidate, event, policy


def rows(kind="exact"):
    attrs = {
        "exact": (("model", "Courage"), ("backdrop", "Blue")),
        "model": (("model", "Courage"), ("backdrop", "Other")),
        "backdrop": (("model", "Other"), ("backdrop", "Blue")),
        "collection": (),
    }[kind]
    return tuple(
        event(i, attributes=attrs, event_at=AT - timedelta(minutes=i * 10)) for i in (1, 2)
    ) + tuple(event(i, attributes=attrs, event_at=AT - timedelta(minutes=60 + i)) for i in (3, 4))


def evaluate(events, p=None, item=None, **changes):
    flags = dict(
        buy_side_verified=True,
        competition_checked=True,
        fee_fields_verified=True,
        concentration_checked=True,
    )
    flags.update(changes)
    return decide(item or candidate(), events, AT, p or policy(), **flags)


@pytest.mark.parametrize(
    "kind,tier,quality",
    [
        ("exact", "EXACT_COMBO", "HIGH"),
        ("model", "MODEL_LEVEL", "MEDIUM"),
        ("backdrop", "BACKDROP_LEVEL", "LOW"),
        ("collection", "COLLECTION_LEVEL", "LOW"),
    ],
)
def test_ladder_prefers_actual_evidence(kind, tier, quality):
    chosen, info = select_comparables(candidate(), rows(kind), AT, policy())
    assert len(chosen) == 4
    assert info["comparable_tier"] == tier
    assert info["evidence_quality"] == quality
    assert info["execution_confirmed"] is False
    assert info["unique_comparable_assets"] == 4
    assert info["dispersion"]["method"] == "MAD"
    assert info["fallback_reason"] is None if kind == "exact" else info["fallback_reason"]


@pytest.mark.parametrize("kind", ["model", "backdrop", "collection"])
def test_lower_tier_collection_policy_continues_all_gates(kind):
    p = replace(policy(), discount_cohort="COLLECTION_LEVEL", comparable_window_seconds=86400)
    result = evaluate(rows(kind), p)
    assert result.decision == "LIQUID_WATCH"
    assert dict(result.context)["comparable_tier"] != "EXACT_COMBO"
    assert dict(result.context)["guard_application"] == "COLLECTION_GUARD_AND_SELECTED_TIER_GUARD"


def test_exact_guard_never_silently_reused_for_fallback():
    result = evaluate(rows("model"))
    assert result.reasons == ("COHORT_CALIBRATION_INCOMPATIBLE",)
    assert result.decision == "SKIP"


@pytest.mark.parametrize(
    "flag,reason",
    [
        ("buy_side_verified", "BUY_SIDE_DEMAND_UNKNOWN"),
        ("competition_checked", "COMPETITION_UNKNOWN"),
        ("fee_fields_verified", "FEE_ECONOMICS_UNKNOWN"),
    ],
)
def test_fallback_never_bypasses_remaining_gates(flag, reason):
    p = replace(policy(), discount_cohort="COLLECTION_LEVEL")
    assert evaluate(rows("collection"), p, **{flag: False}).reasons == (reason,)


def test_fallback_cannot_bypass_liquidity_or_falling_trend():
    p = replace(policy(), discount_cohort="COLLECTION_LEVEL")
    old = tuple(replace(e, event_at=AT - timedelta(hours=3)) for e in rows("model"))
    assert evaluate(old, p).reasons == ("INSUFFICIENT_COLLECTION_LIQUIDITY",)
    falling = tuple(replace(e, price=D(5) if i < 2 else D(10)) for i, e in enumerate(rows("model")))
    assert evaluate(falling, p).reasons == ("FALLING_OR_UNKNOWN_PRICE_TREND",)


def test_no_comparables_missing_sold_and_stale_cannot_alert():
    p = replace(policy(), discount_cohort="COLLECTION_LEVEL")
    assert evaluate((), p).decision == "SKIP"
    assert select_comparables(candidate(), (), AT, p)[1]["coverage"] == "UNKNOWN"
    target_only = tuple(replace(e, asset=candidate().asset) for e in rows())
    assert evaluate(target_only, p).reasons == ("INSUFFICIENT_COLLECTION_LIQUIDITY",)
    chosen, info = select_comparables(candidate(), target_only, AT, p)
    assert chosen == [] and info["fallback_reason"] == "INSUFFICIENT_ANY_COMPARABLE_EVIDENCE"
    stale = replace(
        candidate(), observed_at=AT - timedelta(hours=1), ingested_at=AT - timedelta(hours=1)
    )
    assert evaluate(rows("model"), p, stale).reasons == ("STALE_OR_FUTURE_LISTING",)


def test_dual_guard_cannot_hide_bad_collection_discount_behind_model_premium():
    p = replace(policy(), discount_cohort="COLLECTION_LEVEL")
    expensive = tuple(replace(e, price=D(20)) for e in rows("model"))
    cheap = tuple(
        event(20 + i, price=D(2), attributes=(), event_at=AT - timedelta(minutes=10 + i))
        for i in range(7)
    )
    prior = tuple(
        replace(
            e,
            evidence_id="prior-" + e.evidence_id,
            logical_id="prior-" + e.logical_id,
            asset="prior-" + e.asset,
            event_at=AT - timedelta(minutes=80 + i),
        )
        for i, e in enumerate(cheap)
    )
    result = evaluate(expensive + cheap + prior, p)
    assert result.reasons == ("DISCOUNT_BELOW_CALIBRATED_COLLECTION_THRESHOLD",)
    assert result.discount > D("0.1")


def test_future_metadata_does_not_create_specific_tier():
    p = replace(policy(), discount_cohort="COLLECTION_LEVEL")
    future = tuple(replace(e, attributes_known_at=AT + timedelta(seconds=1)) for e in rows())
    assert select_comparables(candidate(), future, AT, p)[1]["tier"] == "E"
