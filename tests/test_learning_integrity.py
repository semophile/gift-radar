"""Temporal integrity and research registry tests; deterministic synthetic examples."""
# ruff: noqa: F811

from datetime import timedelta

import pytest

from app.learning.features import frames
from app.learning.integrity import (
    FAMILIES,
    drift_diagnostics,
    lifecycle_transition,
    readiness,
    ridge,
)
from app.learning.models import FEATURE_SET, LearningPolicy
from app.learning.training import train
from tests.test_learning import (  # noqa: F401
    AT,
    learning_data,
    learning_policy,
    learning_rows,
    trained,
)


def test_versions_digests_hyperparameters_and_unchanged_gates(trained):
    assert trained.feature_set_version == FEATURE_SET
    assert trained.research["code_digest"] and trained.dataset_digest
    assert trained.research["hyperparameters"]["seed"] == 42
    result = readiness(trained)
    assert result["required_train_ticks"] == 100 and result["required_validation_ticks"] == 24
    assert result["required_train_seconds"] == 7 * 86400
    assert result["required_validation_seconds"] == 2 * 86400
    assert result["folds"] == 2 and result["blockers"]
    assert result["champion"] == "persistence_baseline"
    assert all(
        f["research"]["same_eligible_validation_rows_for_all_families"] for f in trained.folds
    )
    assert all(f["research"]["status"] == "INSUFFICIENT_HISTORY" for f in trained.folds)


def test_registry_cannot_promote_experimental_or_one_fold(trained):
    with pytest.raises(ValueError, match="gates"):
        lifecycle_transition("EXPERIMENTAL", "VALIDATED", trained)
    with pytest.raises(ValueError, match="transition"):
        lifecycle_transition("CANDIDATE", "CHAMPION", trained)
    first = lifecycle_transition("CANDIDATE", "EXPERIMENTAL", trained)
    assert first == lifecycle_transition("CANDIDATE", "EXPERIMENTAL", trained)
    assert not first["auto_promoted"]


def test_linear_challenger_ablations_use_train_only_and_are_deterministic(learning_rows):
    training = learning_rows[:100]
    validation = learning_rows[100:130]
    p, artifact = ridge(training, validation)
    assert (p, artifact) == ridge(training, validation)
    altered = tuple(r.model_copy(update={"label": r.label * 100}) for r in validation)
    assert ridge(training, altered) == (p, artifact)
    for name, indices in FAMILIES.items():
        values, model = ridge(training, validation, indices)
        assert len(values) == len(validation) and model["excluded_features"] == list(indices)
        assert all(v == sorted(v) for v in values), name


def test_future_attributes_identity_and_late_ingestion_cannot_change_vector(
    learning_data, learning_policy
):
    cutoff = AT + timedelta(seconds=600)
    before = frames(learning_data, "42", "TON", cutoff, learning_policy)
    future = learning_data.model_copy(
        update={
            "attributes": learning_data.attributes
            + tuple(
                a.model_copy(
                    update={
                        "name": "future",
                        "observed_at": AT,
                        "ingested_at": cutoff + timedelta(hours=1),
                    }
                )
                for a in learning_data.attributes[:20]
            ),
            "quotes": learning_data.quotes
            + tuple(
                q.model_copy(
                    update={
                        "ingested_at": cutoff + timedelta(hours=1),
                        "price": q.price * 100,
                        "identity_verified_at": cutoff + timedelta(hours=1),
                    }
                )
                for q in learning_data.quotes[:20]
            ),
        }
    )
    assert frames(future, "42", "TON", cutoff, learning_policy) == before


def test_training_asof_excludes_new_mature_labels_and_no_folds_overlap(
    learning_rows, learning_policy
):
    end = AT + timedelta(seconds=79 * 300)
    later = tuple(
        r.model_copy(update={"label_available_at": end + timedelta(days=1), "label": r.label * 10})
        for r in learning_rows[:10]
    )
    first = train(learning_rows, "42", "TON", 300, end, learning_policy)
    assert first == train(learning_rows + later, "42", "TON", 300, end, learning_policy)
    assert first.folds[0]["validation_end"] == first.folds[1]["validation_start"]
    for fold in first.folds:
        assert fold["train_label_cutoff"] < fold["validation_start"]


def test_drift_small_samples_do_not_retrain_or_invent_quality():
    report = drift_diagnostics([], LearningPolicy())
    assert report["status"] == "INSUFFICIENT_DATA"
    assert report["required_ticks"] == 48
