from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.adapters.discovery import confirmed_scope
from app.analytics.models import AnalyticsCapacityError, Dataset
from app.research.engine import default_variants, run_research
from app.research.models import ResearchPolicy, ResearchResult, SufficiencyRules
from app.simulation.models import Strategy
from tests.test_analytics import AT

D = Decimal


@pytest.fixture
def research_data():
    return Dataset.model_validate_json(
        Path("tests/fixtures/research-observations.json").read_text()
    )


def policy(**updates):
    rules = SufficiencyRules(
        minimum_window_seconds=540,
        minimum_observations=70,
        minimum_runs=20,
        minimum_unique_gifts=3,
        minimum_agreement_coverage=D(".05"),
        minimum_closed_outcomes=1,
    )
    return ResearchPolicy(step_seconds=60, rules=rules, **updates)


def study(data, cfg=None):
    return run_research(
        data,
        "42",
        "TON",
        AT,
        AT + timedelta(seconds=600),
        AT + timedelta(seconds=1201),
        policy=cfg or policy(),
    )


def test_predeclared_sweep_and_funnel_match_paper_decisions(research_data):
    report = study(research_data)
    assert len(report.calibration_trials) == 13
    baseline = report.calibration_trials[0]
    assert (baseline.signals, baseline.intents, baseline.hypothetical_fills, baseline.exits) == (
        4,
        1,
        1,
        1,
    )
    diag = baseline.diagnostics
    assert diag.funnel["underpriced_signal"] == baseline.signals
    assert diag.funnel["intents"] == 1 and diag.funnel["hypothetical_fills"] == 1
    assert diag.distributions["opportunity_score"].count > 0
    assert diag.distributions["signed_same_gift_spread_fraction"].count > 0
    assert diag.stale_ratio == 0 and diag.agreement_coverage > 0
    assert diag.unknown_counts["source_agreement_unavailable"] > 0
    assert not report.production_thresholds_changed
    assert report.full_history_baseline.diagnostics.basis.startswith("first_failed_gate")


def test_walkforward_selection_frozen_without_validation_leakage(research_data):
    original = study(research_data)
    changed = research_data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"price": D(100000)})
                if q.source == "portals"
                and q.number == 1
                and q.observed_at > AT + timedelta(seconds=600)
                else q
                for q in research_data.quotes
            )
        }
    )
    alternative = study(changed)
    assert original.calibration_trials == alternative.calibration_trials
    assert original.walk_forward.selected_variant == alternative.walk_forward.selected_variant
    assert original.walk_forward.validation != alternative.walk_forward.validation
    assert original.walk_forward.validation_start > original.walk_forward.calibration_end
    assert original.walk_forward.calibration_sufficiency.status == "SUFFICIENT_FOR_PROXY_RESEARCH"
    assert alternative.walk_forward.validation_sufficiency.status == "INSUFFICIENT_HISTORY"


def test_actual_short_history_insufficient_no_selection_or_forced_fills(research_data):
    report = study(research_data, ResearchPolicy(step_seconds=60))
    assert report.status == "INSUFFICIENT_HISTORY" and not report.history_sufficient
    assert report.walk_forward.selected_variant is None
    assert report.walk_forward.evaluated_variant == "baseline"
    assert report.additional_collection_days > 13
    assert report.walk_forward.calibration_sufficiency.additional_observations > 900
    assert not report.walk_forward.parameters_applied_to_live_collectors
    assert report.walk_forward.parameter_stability_status == "INSUFFICIENT_HISTORY"


def test_sweep_freshness_comparables_agreement_windows_are_separate(research_data):
    report = study(research_data)
    trials = {t.variant.name: t for t in report.calibration_trials}
    assert trials["comparable_requirement:5"].hypothetical_fills == 0
    assert trials["fill_confirmation_window:300"].hypothetical_fills == 0
    assert trials["minimum_agreement:0.8"].hypothetical_fills == 1
    assert trials["discount_threshold:0.3"].signals == 0
    assert report.baseline_strategy.analytics.minimum_comparables == 3
    assert report.baseline_strategy.minimum_opportunity_score == 5


def test_missing_source_cannot_pass_known_agreement_gate(research_data):
    data = research_data.model_copy(
        update={
            "quotes": tuple(q for q in research_data.quotes if q.source != "telegram"),
            "scans": tuple(s for s in research_data.scans if s.source != "telegram"),
        }
    )
    report = study(data)
    for t in report.calibration_trials:
        if t.variant.changed_parameter == "minimum_agreement":
            assert t.signals == 0 and t.hypothetical_fills == 0
            assert t.diagnostics.first_rejections.get("source_agreement_gate", 0) > 0
    assert report.walk_forward.calibration_sufficiency.criteria["known_source_agreement"] is False


def test_future_and_late_ingestion_do_not_leak_into_calibration(research_data):
    original = study(research_data)
    q = research_data.quotes[0].model_copy(
        update={"price": D(1), "ingested_at": AT + timedelta(seconds=1202)}
    )
    a = research_data.attributes[0].model_copy(
        update={"name": "Future", "ingested_at": AT + timedelta(seconds=1202)}
    )
    future = research_data.model_copy(
        update={"quotes": (*research_data.quotes, q), "attributes": (*research_data.attributes, a)}
    )
    assert study(future) == original


def test_research_deterministic_immutable_roundtrip(research_data):
    before = research_data.model_dump_json()
    r = study(research_data)
    assert ResearchResult.model_validate_json(r.model_dump_json()) == r
    flipped = research_data.model_copy(
        update={
            "quotes": tuple(reversed(research_data.quotes)),
            "attributes": tuple(reversed(research_data.attributes)),
            "scans": tuple(reversed(research_data.scans)),
        }
    )
    assert study(flipped) == r
    assert research_data.model_dump_json() == before


def test_capacity_invalid_split_and_no_silent_sampling(research_data):
    with pytest.raises(AnalyticsCapacityError, match="variant"):
        study(research_data, policy(max_variants=2))
    with pytest.raises(AnalyticsCapacityError, match="work"):
        study(research_data, policy(max_work=1))
    with pytest.raises(AnalyticsCapacityError, match="tick"):
        study(research_data, policy(max_ticks_per_period=2))
    with pytest.raises(ValueError, match="split"):
        run_research(research_data, "42", "TON", AT, AT, AT + timedelta(hours=1))
    variants = default_variants(Strategy(step_seconds=60))
    with pytest.raises(ValueError, match="baseline"):
        run_research(
            research_data,
            "42",
            "TON",
            AT,
            AT + timedelta(seconds=600),
            AT + timedelta(seconds=1201),
            policy=policy(),
            variants=tuple(reversed(variants)),
        )


def proofs():
    return [
        {
            "source": "portals",
            "source_collection_id": "route",
            "telegram": {
                "base_gift_id": "42",
                "unique_gift_id": str(i),
                "number": i,
                "title": "Synthetic",
            },
        }
        for i in (1, 2)
    ]


def test_new_mapping_requires_two_distinct_official_gifts_and_catalogue():
    assert confirmed_scope(proofs(), {"42"}, "proof.json").collection_id == "42"
    with pytest.raises(ValueError, match="two_independent"):
        confirmed_scope(proofs()[:1], {"42"}, "proof.json")
    with pytest.raises(ValueError, match="replayed"):
        confirmed_scope([proofs()[0], proofs()[0]], {"42"}, "proof.json")
    with pytest.raises(ValueError, match="catalogue"):
        confirmed_scope(proofs(), {"43"}, "proof.json")
    bad = proofs()
    bad[1]["telegram"]["base_gift_id"] = "43"
    with pytest.raises(ValueError, match="conflicting"):
        confirmed_scope(bad, {"42", "43"}, "proof.json")
