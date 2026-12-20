import hashlib
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from app.analytics.models import AnalyticsCapacityError, AttributeFact, Dataset, QuoteFact, ScanFact
from app.learning.features import examples, frames
from app.learning.models import Cohort, LearningPolicy
from app.learning.prediction import drift, evaluate, forecast
from app.learning.training import load, train

AT = datetime(2026, 9, 1, tzinfo=UTC)
D = Decimal


def uid(value):
    return str(uuid5(NAMESPACE_URL, "synthetic-learning:" + value))


@pytest.fixture
def learning_data():
    """Deterministic multi-source/attribute history, explicitly synthetic."""
    quotes, attrs, scans = [], [], []
    for tick in range(80):
        at = AT + timedelta(seconds=tick * 300)
        for source in ("portals", "tonnel"):
            run = uid(f"run:{tick}:{source}")
            scans.append(
                ScanFact(
                    collection_id="42",
                    source=source,
                    currency="TON",
                    run_id=run,
                    observed_at=at,
                    ingested_at=at,
                    complete=False,
                )
            )
            for number in range(1, 13):
                gift = uid(f"gift:{number}")
                listing = uid(f"listing:{number}:{source}")
                price = D(
                    str(
                        round(
                            10
                            + (number > 6) * 4
                            + number * 0.03
                            + 0.8 * math.sin(tick / 5)
                            + (source == "tonnel") * 0.02,
                            6,
                        )
                    )
                )
                quotes.append(
                    QuoteFact(
                        collection_id="42",
                        currency="TON",
                        source=source,
                        status="listed",
                        gift_id=gift,
                        number=number,
                        listing_id=listing,
                        source_listing_id=str(number),
                        price=price,
                        observed_at=at,
                        ingested_at=at,
                        run_id=run,
                        snapshot_id=uid(f"snapshot:{tick}:{number}:{source}"),
                        identity_verified=True,
                        identity_verified_at=at,
                    )
                )
                for kind, name, rarity in (
                    ("model", "A" if number <= 6 else "B", 10),
                    ("backdrop", "Blue", 30),
                    ("symbol", "Moon" if number % 2 else "Sun", 20),
                ):
                    attrs.append(
                        AttributeFact(
                            gift_id=gift,
                            source=source,
                            kind=kind,
                            name=name,
                            rarity_permille=rarity,
                            observed_at=at,
                            ingested_at=at,
                        )
                    )
    return Dataset(quotes=tuple(quotes), attributes=tuple(attrs), scans=tuple(scans))


@pytest.fixture
def learning_policy():
    return LearningPolicy(horizons=(300,), step_seconds=300, iterations=20)


def test_sparse_attribute_cohorts_do_not_block_valid_collection_learning(learning_data):
    template = learning_data.quotes[0]
    quotes, attributes = [], []
    for number in range(1, 601):
        gift = uid(f"sparse-gift:{number}")
        quotes.append(
            template.model_copy(
                update={
                    "gift_id": gift,
                    "listing_id": uid(f"sparse-listing:{number}"),
                    "snapshot_id": uid(f"sparse-snapshot:{number}"),
                    "number": number,
                    "price": D(10),
                }
            )
        )
        for kind, name in (("model", "Shared"), ("backdrop", f"Unique {number}")):
            attributes.append(
                AttributeFact(
                    gift_id=gift,
                    source=template.source,
                    kind=kind,
                    name=name,
                    rarity_permille=None,
                    observed_at=AT,
                    ingested_at=AT,
                )
            )
    data = Dataset(quotes=tuple(quotes), attributes=tuple(attributes), scans=())
    values, diagnostics = frames(data, "42", "TON", AT, LearningPolicy(max_cohorts=2))
    assert len(values) == 2
    assert diagnostics["small_cohorts"] == 600
    assert all(value.unique_gifts == 600 for value in values.values())
    with pytest.raises(AnalyticsCapacityError, match="cohort_capacity"):
        frames(data, "42", "TON", AT, LearningPolicy(max_cohorts=1))


@pytest.fixture
def learning_rows(learning_data, learning_policy):
    return examples(
        learning_data, "42", "TON", AT + timedelta(seconds=79 * 300), 300, learning_policy
    )[0]


@pytest.fixture
def trained(learning_rows, learning_policy):
    return train(learning_rows, "42", "TON", 300, AT + timedelta(seconds=79 * 300), learning_policy)


def test_actual_quantile_training_json_roundtrip_and_insufficient_history(trained, learning_rows):
    assert trained.status == "EXPERIMENTAL"
    assert trained.model_json and trained.model_sha256 and len(trained.folds) == 2
    assert trained.independent_ticks == 79
    assert all(f["train_label_cutoff"] < f["validation_start"] for f in trained.folds)
    assert not trained.trading_policy_changed
    model = load(trained.model_json, trained.model_sha256)
    predictions = model.predict([list(learning_rows[0].frame.features)], thread_count=1)
    assert predictions.shape == (1, 3)
    with pytest.raises(ValueError, match="integrity"):
        load(trained.model_json + " ", trained.model_sha256)


def test_training_is_deterministic_and_immutable(trained, learning_rows, learning_policy):
    before = tuple(r.model_dump_json() for r in learning_rows)
    repeated = train(
        tuple(reversed(learning_rows)), "42", "TON", 300, trained.as_of, learning_policy
    )
    assert repeated == trained
    assert before == tuple(r.model_dump_json() for r in learning_rows)
    assert hashlib.sha256(trained.model_json.encode()).hexdigest() == trained.model_sha256


def test_future_prices_cannot_change_earlier_features_or_first_fold(learning_data, learning_policy):
    end = AT + timedelta(seconds=79 * 300)
    cutoff = AT + timedelta(seconds=40 * 300)
    changed = learning_data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"price": q.price * D("1.1")}) if q.observed_at >= cutoff else q
                for q in learning_data.quotes
            )
        }
    )
    assert frames(
        learning_data, "42", "TON", cutoff - timedelta(seconds=1), learning_policy
    ) == frames(changed, "42", "TON", cutoff - timedelta(seconds=1), learning_policy)
    a, _ = examples(learning_data, "42", "TON", end, 300, learning_policy)
    b, _ = examples(changed, "42", "TON", end, 300, learning_policy)
    first = train(a, "42", "TON", 300, end, learning_policy)
    second = train(b, "42", "TON", 300, end, learning_policy)
    assert first.folds[0]["train_digest"] == second.folds[0]["train_digest"]
    assert first.dataset_digest != second.dataset_digest


def test_delayed_ingestion_and_identity_verification_cannot_leak(learning_data, learning_policy):
    at = AT + timedelta(seconds=600)
    changed = learning_data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"price": D(100000), "ingested_at": at + timedelta(days=1)})
                if q.observed_at == at
                else q
                for q in learning_data.quotes
            )
        }
    )
    result, _ = frames(changed, "42", "TON", at, learning_policy)
    assert result and all(f.median < 20 for f in result.values())
    unverified = learning_data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"identity_verified_at": at + timedelta(days=1)})
                for q in learning_data.quotes
            )
        }
    )
    assert not frames(unverified, "42", "TON", at, learning_policy)[0]


def test_extreme_ask_annotated_not_silently_removed(learning_data, learning_policy):
    at = AT + timedelta(seconds=600)
    original = learning_data.model_dump_json()
    changed = learning_data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"price": D(100000)}) if q.number == 1 else q
                for q in learning_data.quotes
            )
        }
    )
    result, diagnostic = frames(changed, "42", "TON", at, learning_policy)
    collection = result[Cohort(kind="collection").key]
    assert collection.median < 20 and collection.outlier_count == 2
    assert len(collection.excluded_snapshot_ids) == 2 and diagnostic["outlier_annotations"] > 0
    assert any(q.price == D(100000) for q in changed.quotes)
    assert learning_data.model_dump_json() == original


def test_partial_stale_missing_sources_and_identity_conflicts(learning_data, learning_policy):
    at = AT + timedelta(seconds=79 * 300)
    values, _ = frames(learning_data, "42", "TON", at, learning_policy)
    assert values and all(f.partial and f.confidence <= D(".5") for f in values.values())
    missing = learning_data.model_copy(
        update={"quotes": tuple(q for q in learning_data.quotes if q.source == "portals")}
    )
    single, _ = frames(missing, "42", "TON", at, learning_policy)
    assert single and all(f.sources == ("portals",) for f in single.values())
    assert (
        single[Cohort(kind="collection").key].confidence
        < values[Cohort(kind="collection").key].confidence
    )
    assert not frames(learning_data, "42", "TON", at + timedelta(hours=1), learning_policy)[0]
    conflict = learning_data.model_copy(
        update={
            "attributes": tuple(
                a.model_copy(update={"name": "Mismatch"})
                if a.source == "tonnel" and a.kind == "model"
                else a
                for a in learning_data.attributes
            )
        }
    )
    result, diagnostics = frames(conflict, "42", "TON", at, learning_policy)
    assert not result and diagnostics["attribute_conflicting_gifts"] == 12


def test_forecast_publication_clock_and_no_auto_execution(trained, learning_rows, learning_policy):
    frame = learning_rows[-1].frame.model_copy(
        update={"as_of": trained.as_of + timedelta(seconds=300)}
    )
    published = trained.as_of + timedelta(seconds=1)
    value = forecast(frame, 300, 1, learning_policy, trained, report_recorded_at=published)
    assert value.mode == "experimental_shadow" and value.confidence <= D(".15")
    assert value.low <= value.median <= value.high and value.low > 0
    assert not value.actionable and not value.calibrated_probability
    assert value.model_available_at == published
    absent = forecast(
        frame,
        300,
        2,
        learning_policy,
        trained,
        report_recorded_at=frame.as_of + timedelta(seconds=1),
    )
    assert absent.mode == "persistence_baseline" and absent.model_id is None
    drifted = forecast(frame, 300, 3, learning_policy, trained, True, published)
    assert drifted.mode == "persistence_baseline"
    old = forecast(
        frame.model_copy(update={"as_of": trained.as_of + timedelta(days=10)}),
        300,
        4,
        learning_policy,
        trained,
        report_recorded_at=published,
    )
    assert old.mode == "persistence_baseline"


def test_forecast_feedback_requires_mature_independent_observation(learning_rows, learning_policy):
    frame = learning_rows[0].frame
    value = forecast(frame, 300, 1, learning_policy)
    with pytest.raises(ValueError, match="not_matured"):
        evaluate(value, None, frame.as_of)
    unavailable = evaluate(value, None, value.target_at)
    assert unavailable.status == "unavailable" and "not_a_sale" in unavailable.reason
    follow = frame.model_copy(
        update={
            "as_of": value.target_at,
            "median": frame.median * D("1.1"),
            "latest_observed_at": value.target_at,
            "run_ids": ("new-run",),
        }
    )
    result = evaluate(value, follow, value.target_at)
    assert result.status == "available" and result.absolute_log_error > 0
    assert result.absolute_log_error == result.baseline_absolute_log_error
    carried = follow.model_copy(update={"run_ids": frame.run_ids})
    assert evaluate(value, carried, value.target_at).status == "unavailable"


def test_drift_requires_independent_times_not_many_cohorts(learning_policy):
    policy = learning_policy.model_copy(update={"minimum_live_error_ticks": 3})
    one = dict(
        model_id="model",
        status="available",
        target_at=AT.isoformat(),
        absolute_log_error=0.5,
        baseline_absolute_log_error=0.1,
    )
    assert not drift([one] * 100, "model", policy)
    staggered = [{**one, "target_at": (AT + timedelta(seconds=i)).isoformat()} for i in range(100)]
    assert not drift(staggered, "model", policy)
    rows = [{**one, "target_at": (AT + timedelta(hours=i)).isoformat()} for i in range(3)]
    assert drift(rows, "model", policy)


def test_staggered_cohorts_in_one_bucket_are_not_independent(learning_rows, learning_policy):
    first = learning_rows[0]
    rows = tuple(
        first.model_copy(
            update={
                "frame": first.frame.model_copy(update={"as_of": AT + timedelta(seconds=i)}),
                "target_at": AT + timedelta(seconds=i + 300),
                "label_available_at": AT + timedelta(seconds=i + 301),
            }
        )
        for i in range(100)
    )
    report = train(rows, "42", "TON", 300, AT + timedelta(hours=1), learning_policy)
    assert report.rows == 100 and report.independent_ticks == 1
    assert report.status == "INSUFFICIENT_HISTORY" and report.model_json is None


def test_unchanged_prices_do_not_crash_or_prove_predictive_gain(learning_rows, learning_policy):
    stable = tuple(r.model_copy(update={"label": r.frame.median}) for r in learning_rows)
    report = train(stable, "42", "TON", 300, AT + timedelta(seconds=79 * 300), learning_policy)
    assert report.status != "SHADOW_VALIDATED"
    assert all(f["baseline_mae_log"] == 0 and not f["beats_baseline"] for f in report.folds)
    constant = tuple(
        r.model_copy(
            update={"frame": r.frame.model_copy(update={"features": stable[0].frame.features})}
        )
        for r in stable
    )
    refused = train(constant, "42", "TON", 300, report.as_of, learning_policy)
    assert refused.status == "INSUFFICIENT_HISTORY" and refused.model_json is None
    assert "no_feature_variation_use_persistence_baseline" in refused.reasons


def test_validation_gates_cannot_promote_worse_model(learning_rows, learning_policy, monkeypatch):
    policy = learning_policy.model_copy(
        update={
            "minimum_train_rows": 20,
            "minimum_validation_rows": 5,
            "minimum_train_ticks": 3,
            "minimum_validation_ticks": 2,
            "minimum_train_seconds": 1,
            "minimum_validation_seconds": 1,
        }
    )
    monkeypatch.setattr(
        "app.learning.training.errors",
        lambda *args: dict(
            mae_log=0.2,
            baseline_mae_log=0.1,
            interval_coverage=0.9,
            pinball=0.2,
            baseline_pinball=0.1,
        ),
    )
    result = train(learning_rows, "42", "TON", 300, AT + timedelta(seconds=79 * 300), policy)
    assert result.status == "REJECTED" and not result.trading_policy_changed
    monkeypatch.setattr(
        "app.learning.training.errors",
        lambda *args: dict(
            mae_log=0.01,
            baseline_mae_log=0.1,
            interval_coverage=0.9,
            pinball=0.01,
            baseline_pinball=0.1,
        ),
    )
    passing = train(learning_rows, "42", "TON", 300, result.as_of, policy)
    assert passing.status == "SHADOW_VALIDATED" and not passing.trading_policy_changed


def test_short_history_scope_currency_and_capacity_refused(
    learning_data, learning_rows, learning_policy
):
    tiny = train(learning_rows[:10], "42", "TON", 300, AT + timedelta(days=1), learning_policy)
    assert tiny.status == "INSUFFICIENT_HISTORY" and tiny.model_json is None
    with pytest.raises(ValueError, match="scope_or_horizon"):
        train(learning_rows, "42", "XTR", 300, AT + timedelta(days=1), learning_policy)
    with pytest.raises(AnalyticsCapacityError, match="tick_capacity"):
        examples(
            learning_data,
            "42",
            "TON",
            AT + timedelta(seconds=79 * 300),
            300,
            learning_policy.model_copy(update={"max_ticks": 3}),
        )
    assert not frames(learning_data, "42", "XTR", AT + timedelta(seconds=600), learning_policy)[0]


def test_learning_has_no_marketplace_or_wallet_transport():
    import ast

    for path in Path("app/learning").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        assert not any(name.startswith("app.adapters") for name in imports)
        assert "https://" not in path.read_text(encoding="utf-8")
