"""CPU quantile boosting, purged chronological validation, immutable JSON models."""

import hashlib
import json
import math
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import catboost
from catboost import CatBoostRegressor, Pool

from app.learning.features import FEATURE_NAMES
from app.learning.integrity import (
    FAMILIES,
    blocker_codes,
    code_digest,
    regime_metrics,
    ridge,
    rows_digest,
)
from app.learning.integrity import (
    VERSION as RESEARCH_VERSION,
)
from app.learning.models import (
    EXECUTION_POLICY,
    FEATURE_SET,
    LABEL_POLICY,
    Example,
    LearningPolicy,
    ModelReport,
    identifier,
    time_block,
)


def pinball(actual: float, prediction: float, alpha: float) -> float:
    residual = actual - prediction
    return max(alpha * residual, (alpha - 1) * residual)


def fit(rows: tuple[Example, ...], policy: LearningPolicy) -> str:
    timestamps: dict[datetime, set[datetime]] = {}
    for row in rows:
        timestamps.setdefault(time_block(row.frame.as_of, policy.step_seconds), set()).add(
            row.frame.as_of
        )
    pool = Pool(
        [list(r.frame.features) for r in rows],
        label=[math.log(float(r.label / r.frame.median)) for r in rows],
        weight=[
            r.weight / len(timestamps[time_block(r.frame.as_of, policy.step_seconds)]) for r in rows
        ],
        cat_features=[0, 1],
        feature_names=list(FEATURE_NAMES),
    )
    model = CatBoostRegressor(
        loss_function="MultiQuantile:alpha=0.1,0.5,0.9",
        iterations=policy.iterations,
        depth=policy.depth,
        learning_rate=0.05,
        random_seed=42,
        thread_count=1,
        task_type="CPU",
        verbose=False,
        allow_writing_files=False,
        l2_leaf_reg=5,
        # No random early-stopping holdout; validation stays strictly chronological.
        bootstrap_type="No",
        use_best_model=False,
        # Unchanged asks are valid observations; zero change cannot beat a perfect baseline.
        allow_const_label=True,
    )
    model.fit(pool)
    with TemporaryDirectory(prefix="gift-radar-model-") as directory:
        path = Path(directory) / "model.json"
        model.save_model(str(path), format="json", pool=pool)
        payload = json.loads(path.read_text(encoding="utf-8"))
    for field in ("train_finish_time", "model_guid"):
        payload.get("model_info", {}).pop(field, None)
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


@lru_cache(maxsize=4)
def load(payload: str, expected_hash: str) -> CatBoostRegressor:
    if (
        len(payload.encode()) > 8_000_000
        or hashlib.sha256(payload.encode()).hexdigest() != expected_hash
    ):
        raise ValueError("learning_model_integrity_error")
    document = json.loads(payload)
    if not isinstance(document, dict) or "oblivious_trees" not in document:
        raise ValueError("unsupported_learning_model_format")
    model = CatBoostRegressor()
    with TemporaryDirectory(prefix="gift-radar-load-") as directory:
        path = Path(directory) / "model.json"
        path.write_text(payload, encoding="utf-8")
        model.load_model(str(path), format="json")
    return model


def residuals(model: CatBoostRegressor, features) -> list[list[float]]:
    predictions = model.predict(features, thread_count=1)
    result = []
    for row in predictions:
        values = sorted(float(v) for v in row)
        if len(values) != 3 or any(not math.isfinite(v) for v in values):
            raise ValueError("nonfinite_learning_prediction")
        result.append([max(-3.0, min(3.0, v)) for v in values])
    return result


def errors(
    rows: tuple[Example, ...], predicted: list[list[float]], step_seconds: int = 3600
) -> dict[str, float]:
    # Macro-average by feature time, rather than counting correlated cohorts as extra evidence.
    blocks: dict[datetime, list[tuple[float, float, float, float, float]]] = {}
    for row, values in zip(rows, predicted, strict=True):
        actual = math.log(float(row.label / row.frame.median))
        baseline = [
            math.log(float(row.frame.low / row.frame.median)),
            0.0,
            math.log(float(row.frame.high / row.frame.median)),
        ]
        scores = (
            abs(actual - values[1]),
            abs(actual),
            float(values[0] <= actual <= values[2]),
            sum(pinball(actual, p, a) for p, a in zip(values, (0.1, 0.5, 0.9), strict=True)) / 3,
            sum(pinball(actual, p, a) for p, a in zip(baseline, (0.1, 0.5, 0.9), strict=True)) / 3,
        )
        blocks.setdefault(time_block(row.frame.as_of, step_seconds), []).append(scores)
    names = ("mae_log", "baseline_mae_log", "interval_coverage", "pinball", "baseline_pinball")
    return {
        name: sum(sum(s[i] for s in block) / len(block) for block in blocks.values()) / len(blocks)
        for i, name in enumerate(names)
    }


def train(
    rows: tuple[Example, ...],
    collection_id: str,
    currency,
    horizon: int,
    end: datetime,
    policy: LearningPolicy,
    diagnostics: dict | None = None,
) -> ModelReport:
    rows = tuple(
        sorted(
            (r for r in rows if r.label_available_at <= end),
            key=lambda r: (r.frame.as_of, r.frame.cohort.key),
        )
    )
    if len(rows) > policy.max_rows:
        raise ValueError("learning_row_capacity_exceeded")
    if any(
        r.frame.collection_id != collection_id
        or r.frame.currency != currency
        or (r.target_at - r.frame.as_of).total_seconds() != horizon
        or r.frame.feature_set_version != FEATURE_SET
        or len(r.frame.features) != len(FEATURE_NAMES)
        for r in rows
    ):
        raise ValueError("learning_scope_or_horizon_mismatch")
    digest = hashlib.sha256("".join(r.model_dump_json() for r in rows).encode()).hexdigest()
    implementation = code_digest()
    key = identifier(
        policy.model_dump_json(),
        collection_id,
        currency,
        horizon,
        end,
        digest,
        catboost.__version__,
        FEATURE_SET,
        LABEL_POLICY,
        EXECUTION_POLICY,
        RESEARCH_VERSION,
        implementation,
    )
    times = sorted({time_block(r.frame.as_of, policy.step_seconds) for r in rows})
    common = dict(
        id=key,
        collection_id=collection_id,
        currency=currency,
        horizon_seconds=horizon,
        as_of=end,
        dataset_digest=digest,
        research={
            "version": RESEARCH_VERSION,
            "feature_set_version": FEATURE_SET,
            "label_policy_version": LABEL_POLICY,
            "execution_evidence_policy_version": EXECUTION_POLICY,
            "code_digest": implementation,
            "training_cutoff": end.isoformat(),
            "retrain_reason": "scheduled_checkpoint_or_policy_change_or_first_training",
            "hyperparameters": {
                "iterations": policy.iterations,
                "depth": policy.depth,
                "seed": 42,
                "learning_rate": 0.05,
                "l2_leaf_reg": 5,
            },
            "sample_weight_version": "confidence_and_inverse_cohort_tick_mass_v1",
            "family_selection": "fixed_existing_catboost_not_selected_from_validation_scores",
            "champion": "persistence_baseline",
            "ensembles": "NOT_ENABLED_without_oos_improvement",
            "ablation_scope": "numeric_ridge_feature_families_not_catboost_importance",
            "uncertainty": "UNCERTAINTY_UNVALIDATED_until_two_quality_folds",
        },
        policy=policy,
        rows=len(rows),
        independent_ticks=len(times),
        diagnostics=diagnostics or {},
    )
    reasons: list[str] = []
    folds = []
    if len(rows) < 20 or len(times) < 6:
        return ModelReport(
            **common,
            status="INSUFFICIENT_HISTORY",
            reasons=("not_enough_mature_labels_or_independent_ticks",),
        )
    if len({r.frame.features for r in rows}) < 2:
        return ModelReport(
            **common,
            status="INSUFFICIENT_HISTORY",
            reasons=("no_feature_variation_use_persistence_baseline",),
        )
    boundaries = [times[len(times) // 2], times[3 * len(times) // 4], end]
    for start, stop in zip(boundaries, boundaries[1:], strict=False):
        training = tuple(r for r in rows if r.frame.as_of < start and r.label_available_at < start)
        validation = tuple(
            r for r in rows if start <= r.frame.as_of < stop and r.label_available_at <= stop
        )
        train_ticks = sorted({time_block(r.frame.as_of, policy.step_seconds) for r in training})
        val_ticks = sorted({time_block(r.frame.as_of, policy.step_seconds) for r in validation})
        if len(training) < 20 or not validation or len(train_ticks) < 3:
            reasons.append("purged_fold_has_too_few_labels")
            continue
        if len({r.frame.features for r in training}) < 2:
            reasons.append("purged_fold_has_no_feature_variation")
            continue
        payload = fit(training, policy)
        model = load(payload, hashlib.sha256(payload.encode()).hexdigest())
        held_out_predictions = residuals(model, [list(r.frame.features) for r in validation])
        metrics = errors(validation, held_out_predictions, policy.step_seconds)
        quality = (
            len(training) >= policy.minimum_train_rows
            and len(validation) >= policy.minimum_validation_rows
            and len(train_ticks) >= policy.minimum_train_ticks
            and len(val_ticks) >= policy.minimum_validation_ticks
            and (train_ticks[-1] - train_ticks[0]).total_seconds() >= policy.minimum_train_seconds
            and (val_ticks[-1] - val_ticks[0]).total_seconds() >= policy.minimum_validation_seconds
        )
        research = {
            "status": "INSUFFICIENT_HISTORY",
            "training_rows_digest": rows_digest(training),
            "validation_rows_digest": rows_digest(validation),
            "same_eligible_validation_rows_for_all_families": True,
            "baseline": {
                "model": "persistence_observed_cohort_median",
                "mae_log": metrics["baseline_mae_log"],
                "pinball": metrics["baseline_pinball"],
            },
            "families": [
                {
                    "id": identifier(key, start, "catboost"),
                    "model": "catboost_cpu_multi_quantile",
                    "metrics": metrics,
                }
            ],
            "causal_quality_regimes": regime_metrics(
                validation, held_out_predictions, policy.step_seconds
            ),
            "ablations": [],
        }
        # No expensive research runs before the unchanged calendar/sample gates.
        # Large research datasets are explicitly refused, never silently sampled.
        if quality and len(training) <= 5000:
            research["status"] = "HELD_OUT_RESEARCH_ONLY"
            try:
                predictions, artifact = ridge(
                    training, validation, step_seconds=policy.step_seconds
                )
                research["families"].append(
                    {
                        "model": artifact["algorithm"],
                        "id": identifier(key, start, artifact["algorithm"]),
                        "artifact": artifact,
                        "metrics": errors(validation, predictions, policy.step_seconds),
                        "auto_selected": False,
                    }
                )
                for name, indices in FAMILIES.items():
                    predictions, _ = ridge(training, validation, indices, policy.step_seconds)
                    research["ablations"].append(
                        {
                            "excluded_family": name,
                            "metrics": errors(validation, predictions, policy.step_seconds),
                            "interpretation": "predictive_association_not_causality",
                        }
                    )
            except Exception as exc:
                research.update(
                    status="CHALLENGER_FAILED_BASELINE_CONTINUES", error_code=type(exc).__name__
                )
        elif quality:
            research["status"] = "RESEARCH_CAPACITY_REFUSED"
        beats = (
            metrics["mae_log"] < metrics["baseline_mae_log"] * (1 - policy.minimum_improvement)
            and metrics["pinball"] < metrics["baseline_pinball"]
            and metrics["interval_coverage"] >= policy.minimum_interval_coverage
        )
        folds.append(
            dict(
                train_rows=len(training),
                validation_rows=len(validation),
                train_ticks=len(train_ticks),
                validation_ticks=len(val_ticks),
                train_label_cutoff=max(r.label_available_at for r in training).isoformat(),
                validation_start=start.isoformat(),
                validation_end=stop.isoformat(),
                train_digest=hashlib.sha256(payload.encode()).hexdigest(),
                quality_sufficient=quality,
                quality_blockers=blocker_codes(
                    training, validation, train_ticks, val_ticks, policy
                ),
                train_span_seconds=(train_ticks[-1] - train_ticks[0]).total_seconds(),
                validation_span_seconds=(val_ticks[-1] - val_ticks[0]).total_seconds(),
                research=research,
                beats_baseline=beats,
                **metrics,
            )
        )
    sufficient = len(folds) == 2 and all(f["quality_sufficient"] for f in folds)
    status: Literal["EXPERIMENTAL", "SHADOW_VALIDATED", "REJECTED"] = "EXPERIMENTAL"
    if not sufficient:
        reasons.append("insufficient_history_for_two_independent_validation_windows")
    elif all(f["beats_baseline"] for f in folds):
        status = "SHADOW_VALIDATED"
    else:
        status = "REJECTED"
        reasons.append("candidate_did_not_pass_baseline_and_interval_gates")
    payload = fit(rows, policy)
    return ModelReport(
        **common,
        status=status,
        reasons=tuple(sorted(set(reasons))),
        folds=tuple(folds),
        model_json=payload,
        model_sha256=hashlib.sha256(payload.encode()).hexdigest(),
        library_version=catboost.__version__,
        trained_until=max(r.label_available_at for r in rows),
        categories=tuple(sorted({r.frame.cohort.key for r in rows})),
    )
