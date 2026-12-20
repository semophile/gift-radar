"""Deterministic synthetic labels, chronology, censoring and calibrated shadow gates."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.analytics.models import Dataset
from app.sales.models import OfficialSaleFact, ProviderFact, SalesDataset
from app.sales.research import (
    HorizonLabel,
    chronological_folds,
    from_sales_data,
    isotonic_fit,
    isotonic_predict,
    kaplan_meier,
    label_episode,
    labels_for,
    metrics,
    model_status,
    opportunity_v2,
    run_research,
    sale_probability,
    survival_records,
)
from app.sales.research_models import (
    ContinuityProof,
    OutcomeFact,
    ResearchEpisode,
    SaleResearchDataset,
    SaleResearchPolicy,
)

AT = datetime(2026, 1, 1, tzinfo=UTC)


def episode(**updates):
    values = dict(
        id="episode",
        gift_id="gift",
        listing_id="listing",
        collection_id="42",
        currency="TON",
        source="telegram",
        as_of=AT,
        observed_at=AT,
        ingested_at=AT,
        identity_verified=True,
        baseline_snapshot_id="baseline",
        baseline_observed_at=AT - timedelta(minutes=1),
        baseline_ingested_at=AT - timedelta(seconds=50),
        baseline_last_sale_at=AT - timedelta(days=1),
    )
    values.update(updates)
    return ResearchEpisode(**values)


def outcome(**updates):
    values = dict(
        id="sale",
        gift_id="gift",
        event_at=AT + timedelta(minutes=30),
        observed_at=AT + timedelta(minutes=31),
        ingested_at=AT + timedelta(minutes=32),
        classification="CONFIRMED_OFFICIAL_SALE",
        baseline_observed_at=AT,
        prior_last_sale_at=AT - timedelta(days=1),
    )
    values.update(updates)
    return OutcomeFact(**values)


def proof(**updates):
    values = dict(
        id="proof",
        gift_id="gift",
        listing_id="listing",
        from_at=AT,
        until_at=AT + timedelta(hours=2),
        observed_at=AT + timedelta(hours=2),
        ingested_at=AT + timedelta(hours=2),
        kind="continuous_active_source_contract",
        contract_evidence_id="synthetic-contract",
    )
    values.update(updates)
    return ContinuityProof(**values)


@pytest.mark.parametrize(
    "classification",
    ["HISTORICAL_LAST_SALE", "OWNER_CHANGED", "UNLISTED_AMBIGUOUS", "RELISTED", "TRANSFER"],
)
def test_non_sale_events_never_positive_or_negative(classification):
    data = SaleResearchDataset(outcomes=(outcome(classification=classification),))
    label, reason = label_episode(episode(), data, 3600, AT + timedelta(hours=3))
    assert label is None and "censored_not_negative" in reason


def test_old_first_sale_is_not_transition_and_event_knowledge_clocks_gate_labels():
    old = outcome(classification="HISTORICAL_LAST_SALE", event_at=AT - timedelta(days=1))
    late = outcome(ingested_at=AT + timedelta(hours=4))
    data = SaleResearchDataset(outcomes=(old, late))
    assert label_episode(episode(), data, 3600, AT + timedelta(hours=3))[0] is None
    actual, _ = label_episode(episode(), data, 3600, AT + timedelta(hours=5))
    assert actual is not None and actual.positive and actual.known_at == late.ingested_at
    with pytest.raises(ValidationError, match="old_last_sale"):
        outcome(prior_last_sale_at=AT + timedelta(hours=1))


def test_discrete_partial_or_complete_active_observations_do_not_prove_negative():
    discrete = proof(kind="discrete_snapshot", contract_evidence_id=None)
    value, reason = label_episode(
        episode(), SaleResearchDataset(continuity=(discrete,)), 3600, AT + timedelta(hours=3)
    )
    assert value is None and "censored" in reason
    proven, _ = label_episode(
        episode(), SaleResearchDataset(continuity=(proof(),)), 3600, AT + timedelta(hours=3)
    )
    assert proven is not None and not proven.positive
    with pytest.raises(ValidationError, match="provenance"):
        proof(contract_evidence_id=None)


def test_conflicting_positive_and_continuity_is_excluded_and_immaturity_not_negative():
    data = SaleResearchDataset(outcomes=(outcome(),), continuity=(proof(),))
    assert label_episode(episode(), data, 3600, AT + timedelta(hours=3))[1].endswith("conflict")
    assert label_episode(episode(), data, 3600, AT + timedelta(minutes=45))[1] == "immature_horizon"


def test_feature_baseline_clocks_refuse_backfill_leakage_and_nonfinite_features():
    with pytest.raises(ValidationError, match="feature_knowledge"):
        episode(ingested_at=AT + timedelta(seconds=1))
    with pytest.raises(ValidationError, match="backfill"):
        episode(baseline_ingested_at=AT + timedelta(seconds=1))
    with pytest.raises(ValidationError, match="nonfinite"):
        episode(numeric_features=(float("inf"),) + (None,) * 7)
    with pytest.raises(ValidationError, match="first_episode_event"):
        outcome(first_event_in_episode_proven=True)


def test_labels_one_per_gift_and_currency_scopes_are_separate():
    data = SaleResearchDataset(
        episodes=(
            episode(),
            episode(id="second", listing_id="other"),
            episode(id="stars", currency="XTR", gift_id="othergift"),
        ),
        outcomes=(outcome(),),
    )
    ton, reasons = labels_for(data, "42", "TON", 3600, AT + timedelta(hours=3))
    stars, _ = labels_for(data, "42", "XTR", 3600, AT + timedelta(hours=3))
    assert len(ton) == 1 and not stars
    assert reasons["repeated_gift_excluded_from_independent_sample"] == 1


def test_purged_folds_exclude_future_label_knowledge_and_overlapping_horizons():
    start, end = AT, AT + timedelta(days=40)
    rows = (
        HorizonLabel(episode(), AT + timedelta(days=1), AT + timedelta(days=1), True, "1"),
        HorizonLabel(
            episode(id="late"), AT + timedelta(days=1), AT + timedelta(days=21), True, "2"
        ),
        HorizonLabel(
            episode(id="overlap", as_of=AT + timedelta(days=19)),
            AT + timedelta(days=21),
            AT + timedelta(days=21),
            True,
            "3",
        ),
    )
    folds, boundaries = chronological_folds(rows, start, end)
    assert len(folds[0]) == 1 and not folds[1] and not folds[2]
    assert boundaries[1] == AT + timedelta(days=20)


def test_kaplan_meier_ties_right_censoring_and_unreached_quantiles():
    result = kaplan_meier([(1, True), (2, True), (2, True), (2, False), (5, False)])
    assert result["curve"][0]["survival_estimate"] == pytest.approx(0.8)
    assert result["curve"][1]["at_risk"] == 4
    assert result["curve"][1]["survival_estimate"] == pytest.approx(0.4)
    assert result["quantiles_seconds"]["P50"] == 2
    assert result["quantiles_seconds"]["P75"] is None
    assert result["right_censored"] == 2 and not result["calibrated"]
    assert kaplan_meier([])["status"] == "INSUFFICIENT_HISTORY"


def test_sparse_last_sale_transition_is_interval_censored_not_exact_first_exit_time():
    data = SaleResearchDataset(outcomes=(outcome(),))
    records, exclusions = survival_records(data, [episode()], AT + timedelta(hours=3))
    assert not records and exclusions == {"interval_censored_first_sale_unproven": 1}
    exact = outcome(
        first_event_in_episode_proven=True, first_event_proof_id="synthetic-first-event"
    )
    records, _ = survival_records(
        SaleResearchDataset(outcomes=(exact,)), [episode()], AT + timedelta(hours=3)
    )
    assert records == [(1800, True)]


def test_calibration_metrics_logloss_brier_reliability_precision_and_no_tie_lift():
    result = metrics([False, False, True, True], [0.1, 0.2, 0.8, 0.9])
    assert result["brier"] == pytest.approx(0.025)
    assert result["precision"] == 1 and result["recall"] == 1 and result["lift_vs_baseline"] == 2
    tied = metrics([False, True] * 50, [0.5] * 100)
    bins = [value for value in tied["sale_rate_by_prediction_decile"] if value["count"]]
    assert len(bins) == 1 and bins[0]["lift_vs_sample_baseline"] == 1
    with pytest.raises(ValueError, match="invalid_probability"):
        metrics([True], [float("nan")])


def test_isotonic_pooling_is_monotone_and_calibration_separate_from_validation():
    curve = isotonic_fit([0.1, 0.2, 0.3, 0.4], [True, False, True, False])
    predictions = isotonic_predict(curve, [0, 0.1, 0.3, 0.5, 1])
    assert predictions == sorted(predictions) and predictions == [0.5] * 5


def test_current_sparse_partial_dataset_reports_insufficient_and_no_probability():
    data = SaleResearchDataset(episodes=(episode(),), outcomes=(outcome(),))
    before = data.model_dump_json()
    report = run_research(data, "42", "TON", AT + timedelta(days=8))
    assert report.status == "INSUFFICIENT_HISTORY" and report.probability is None
    assert not report.calibrated and not report.ask_model_replaced and not report.thresholds_changed
    assert all(row["probability"] is None for row in report.horizons)
    assert all(row["negative_labels"] == 0 for row in report.horizons)
    assert before == data.model_dump_json()
    future = data.model_copy(update={"outcomes": (outcome(ingested_at=AT + timedelta(days=10)),)})
    earlier = run_research(future, "42", "TON", AT + timedelta(days=8))
    assert all(row["positive_labels"] == 0 for row in earlier.horizons)


def test_opportunity_v2_never_imputes_costs_or_invents_profit_formula():
    value = opportunity_v2(underpricing=Decimal(".2"), data_quality=Decimal(".5"))
    assert value["score"] is None and value["expected_profit"] is None
    assert value["components"]["costs"] is None
    assert value["components"]["sale_probability"] is None
    assert not value["trading_enabled"] and not value["existing_phase4_score_replaced"]


def test_real_read_model_bridge_frozen_after_known_baseline_without_discrete_negatives():
    analytics = Dataset.model_validate_json(
        Path("tests/fixtures/analytics-observations.json").read_text()
    )
    q = analytics.quotes[0]
    before = q.observed_at - timedelta(minutes=1)
    baseline = ProviderFact(
        id="baseline",
        gift_id=q.gift_id,
        collection_id=q.collection_id,
        observed_at=before,
        ingested_at=before,
        currency="USD",
        estimates={},
        reported_sale_event_at=before - timedelta(days=5),
    )
    at = q.observed_at + timedelta(days=2)
    sale = OfficialSaleFact(
        id="official",
        gift_id=q.gift_id,
        collection_id=q.collection_id,
        event_at=q.observed_at + timedelta(minutes=1),
        observed_at=q.observed_at + timedelta(minutes=2),
        ingested_at=q.observed_at + timedelta(minutes=3),
        currency="USD",
        price_minor=3000,
        venue="unknown",
    )
    actual = from_sales_data(
        SalesDataset(analytics=analytics, values=(baseline,), sales=(sale,)), at
    )
    assert actual.episodes and len(actual.outcomes) == 1 and not actual.continuity
    assert actual.episodes[0].baseline_snapshot_id == "baseline"
    assert actual.episodes[0].numeric_features[-3:] == (None, None, None)
    assert not actual.outcomes[0].first_event_in_episode_proven
    # Known later provider metadata cannot backfill a prior prediction's baseline.
    delayed = baseline.model_copy(update={"ingested_at": at + timedelta(seconds=1)})
    assert not from_sales_data(SalesDataset(analytics=analytics, values=(delayed,)), at).episodes


@pytest.fixture(scope="module")
def supported_synthetic_history():
    episodes, outcomes, continuity = [], [], []
    for index in range(4200):
        at = AT + timedelta(seconds=index * 40 * 86400 / 4200)
        row = episode(
            id=str(index),
            gift_id=str(index),
            listing_id=str(index),
            as_of=at,
            observed_at=at,
            ingested_at=at,
            baseline_observed_at=at - timedelta(seconds=2),
            baseline_ingested_at=at - timedelta(seconds=1),
            baseline_last_sale_at=at - timedelta(days=1),
            numeric_features=(float(index % 2),) + (None,) * 7,
        )
        episodes.append(row)
        if index % 2:
            outcomes.append(
                outcome(
                    id=str(index),
                    gift_id=str(index),
                    event_at=at + timedelta(minutes=30),
                    observed_at=at + timedelta(minutes=31),
                    ingested_at=at + timedelta(minutes=32),
                    baseline_observed_at=at,
                    prior_last_sale_at=at - timedelta(days=1),
                    first_event_in_episode_proven=True,
                    first_event_proof_id="synthetic-complete-first-event-contract",
                )
            )
        else:
            continuity.append(
                proof(
                    id=str(index),
                    gift_id=str(index),
                    listing_id=str(index),
                    from_at=at,
                    until_at=at + timedelta(hours=2),
                    observed_at=at + timedelta(hours=2),
                    ingested_at=at + timedelta(hours=2),
                )
            )
    return SaleResearchDataset(
        episodes=tuple(episodes), outcomes=tuple(outcomes), continuity=tuple(continuity)
    )


def test_real_classifier_synthetic_calibration_validation_gates_and_determinism(
    supported_synthetic_history,
):
    policy = SaleResearchPolicy(horizons=(3600,))
    at = AT + timedelta(days=40)
    report = run_research(supported_synthetic_history, "42", "TON", at, policy)
    assert report.status == "SHADOW_VALIDATED"
    horizon = report.horizons[0]
    assert horizon["selected_candidate"] == "A_horizon_classifier"
    assert horizon["calibrated"] and horizon["validation_gates_passed"]
    assert all(fold["sufficient"] for fold in horizon["folds"].values())
    assert report == run_research(supported_synthetic_history, "42", "TON", at, policy)


def test_baseline_like_classifier_cannot_be_published_as_validated(
    supported_synthetic_history, monkeypatch
):
    def no_edge(train, calibration, validation, policy):
        return [0.5] * len(calibration), [0.5] * len(validation)

    monkeypatch.setattr("app.sales.research.fit_classifier", no_edge)
    report = run_research(
        supported_synthetic_history,
        "42",
        "TON",
        AT + timedelta(days=40),
        SaleResearchPolicy(horizons=(3600,)),
    )
    assert report.status == "EXPERIMENTAL" and not report.calibrated
    assert report.probability is None and report.horizons[0]["probability"] is None


def test_forecast_percent_only_after_validation_and_within_supported_features(
    supported_synthetic_history,
):
    at = AT + timedelta(days=40)
    current = episode(
        id="current",
        gift_id="current",
        listing_id="current",
        as_of=at,
        observed_at=at,
        ingested_at=at,
        numeric_features=(1.0,) + (None,) * 7,
    )
    policy = SaleResearchPolicy(horizons=(3600,))
    result = sale_probability(supported_synthetic_history, current, 3600, at, policy)
    assert result["status"] == "SHADOW_VALIDATED" and result["calibrated"]
    assert 0.9 < result["probability"] < 1 and not result["trading_enabled"]
    outlier = current.model_copy(update={"numeric_features": (100000.0,) + (None,) * 7})
    blocked = sale_probability(supported_synthetic_history, outlier, 3600, at, policy)
    assert blocked["status"] == "LOW_CONFIDENCE" and blocked["probability"] is None


def test_no_forecast_percentage_on_sparse_data_or_insufficient_cohort(supported_synthetic_history):
    at = AT + timedelta(days=40)
    current = episode(as_of=at, observed_at=at, ingested_at=at)
    result = sale_probability(SaleResearchDataset(), current, 3600, at)
    assert result["status"] == "INSUFFICIENT_HISTORY" and result["probability"] is None
    rare = current.model_copy(update={"categories": ("never_seen", "rare", "rare", "rare")})
    result = sale_probability(
        supported_synthetic_history, rare, 3600, at, SaleResearchPolicy(horizons=(3600,))
    )
    assert result["status"] == "LOW_CONFIDENCE" and result["probability"] is None


def test_get_status_never_trains_even_if_synthetic_history_becomes_sufficient(
    supported_synthetic_history, monkeypatch
):
    def forbidden(*args):
        raise AssertionError("Status read must not fit classifiers")

    monkeypatch.setattr("app.sales.research.fit_classifier", forbidden)
    status = model_status(
        supported_synthetic_history,
        "42",
        "TON",
        AT + timedelta(days=40),
        SaleResearchPolicy(horizons=(3600,)),
    )
    assert status["status"] == "EXPERIMENTAL" and not status["calibrated"]
    assert not status["training_triggered"] and status["persisted_validation_artifact"] is None
    assert status["horizons"][0]["probability"] is None
