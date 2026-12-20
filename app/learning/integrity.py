"""Small deterministic research registry; no model selection from training error.

Additional families/ablations run only after the existing calendar and independent
tick gates are met. They never change the production forecast selection policy.
"""

import hashlib
import math
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from app.learning.features import FEATURE_NAMES
from app.learning.models import identifier

FAMILIES = {
    "ask_distribution": (2, 3, 4),
    "freshness_quality": (5, 6, 7, 8),
    "rarity": (9,),
    "marketplace": tuple(range(10, len(FEATURE_NAMES))),
}
VERSION = "learning-research-integrity-v1"


def regime_metrics(rows, predictions, step_seconds):
    """Versioned feature-time quality regimes; no future-return classification."""
    from app.learning.training import errors

    grouped = defaultdict(list)
    for row, prediction in zip(rows, predictions, strict=True):
        dispersion = float(row.frame.features[3])
        activity = row.frame.unique_gifts
        name = (
            ("high_dispersion" if dispersion >= 0.25 else "low_dispersion")
            + ":"
            + ("broad_observed_cohort" if activity >= 10 else "small_observed_cohort")
        )
        grouped[name].append((row, prediction))
    return {
        "version": "causal_observed_dispersion_cohort_size_v1",
        "definitions": {"dispersion_boundary": 0.25, "cohort_size_boundary": 10},
        "not_volatility_or_transaction_activity": True,
        "items": {
            name: {
                "rows": len(values),
                "metrics": errors(
                    tuple(v[0] for v in values), [v[1] for v in values], step_seconds
                ),
            }
            for name, values in sorted(grouped.items())
        },
    }


@lru_cache(maxsize=1)
def code_digest():
    # Runtime code changes are loaded by the existing supervised restart.
    # Freeze this process's implementation manifest; no per-forecast file IO.
    root = Path(__file__).parent
    files = [
        root / name
        for name in ("features.py", "models.py", "training.py", "integrity.py", "prediction.py")
    ]
    files += [root.parent / "repository.py"]
    files += [root.parent / "analytics" / name for name in ("engine.py", "models.py", "robust.py")]
    return hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()


def rows_digest(rows):
    return hashlib.sha256("".join(r.model_dump_json() for r in rows).encode()).hexdigest()


def vector(row, excluded=()):
    return [
        0.0 if i in excluded else float(row.frame.features[i]) for i in range(2, len(FEATURE_NAMES))
    ]


def ridge(training, validation, excluded=(), step_seconds=3600):
    """Fixed L2 log-return challenger. Pure Python bounded coordinate descent.

    Scaling, fitting, and residual quantiles use training only. Categorical
    attribute names aren't ordinal-encoded; this family uses numeric features.
    Weights retain the existing independent time-block mass convention.
    """
    xs = [vector(r, excluded) for r in training]
    ys = [math.log(float(r.label / r.frame.median)) for r in training]
    from app.learning.models import time_block

    clocks = defaultdict(set)
    for row in training:
        clocks[time_block(row.frame.as_of, step_seconds)].add(row.frame.as_of)
    weights = [r.weight / len(clocks[time_block(r.frame.as_of, step_seconds)]) for r in training]
    mass = sum(weights)
    means = [
        sum(w * x[j] for x, w in zip(xs, weights, strict=True)) / mass for j in range(len(xs[0]))
    ]
    scales = [
        max(
            1e-6,
            math.sqrt(
                sum(w * (x[j] - means[j]) ** 2 for x, w in zip(xs, weights, strict=True)) / mass
            ),
        )
        for j in range(len(means))
    ]
    z = [[(v - means[j]) / scales[j] for j, v in enumerate(x)] for x in xs]
    intercept = sum(w * y for w, y in zip(weights, ys, strict=True)) / mass
    coefficients = [0.0] * len(means)
    residual = [y - intercept for y in ys]
    for _ in range(30):
        for j in range(len(means)):
            prior = coefficients[j]
            updated = sum(
                w * x[j] * (e + prior * x[j]) for w, x, e in zip(weights, z, residual, strict=True)
            ) / (sum(w * x[j] ** 2 for w, x in zip(weights, z, strict=True)) + mass * 1.0)
            coefficients[j] = updated
            residual = [e - (updated - prior) * x[j] for e, x in zip(residual, z, strict=True)]
    ordered = sorted(residual)
    quantiles = [
        ordered[min(len(ordered) - 1, int((len(ordered) - 1) * q))] for q in (0.1, 0.5, 0.9)
    ]
    predictions = []
    for row in validation:
        x = vector(row, excluded)
        center = intercept + sum(
            c * (v - m) / s for c, v, m, s in zip(coefficients, x, means, scales, strict=True)
        )
        predictions.append([max(-3.0, min(3.0, center + q)) for q in quantiles])
    artifact = {
        "algorithm": "fixed_l2_log_return_coordinate_descent_v1",
        "l2": 1.0,
        "passes": 30,
        "means": means,
        "scales": scales,
        "coefficients": coefficients,
        "intercept": intercept,
        "training_residual_quantiles": quantiles,
        "excluded_features": list(excluded),
    }
    return predictions, artifact


def blocker_codes(training, validation, train_ticks, val_ticks, policy):
    requirements = (
        (len(training), policy.minimum_train_rows, "training_rows"),
        (len(validation), policy.minimum_validation_rows, "validation_rows"),
        (len(train_ticks), policy.minimum_train_ticks, "training_ticks"),
        (len(val_ticks), policy.minimum_validation_ticks, "validation_ticks"),
        (
            (train_ticks[-1] - train_ticks[0]).total_seconds() if train_ticks else 0,
            policy.minimum_train_seconds,
            "training_calendar",
        ),
        (
            (val_ticks[-1] - val_ticks[0]).total_seconds() if val_ticks else 0,
            policy.minimum_validation_seconds,
            "validation_calendar",
        ),
    )
    return [name for observed, required, name in requirements if observed < required]


def readiness(report):
    p = report.policy
    blockers = sorted(set(code for f in report.folds for code in f.get("quality_blockers", [])))
    if len(report.folds) < 2:
        blockers.append("two_purged_folds_required")
    if not blockers and report.status != "SHADOW_VALIDATED":
        blockers.extend(report.reasons or ("baseline_or_interval_gates",))
    if not report.folds:
        blockers.extend(report.reasons)
    return {
        "model_id": report.id,
        "dimension": [report.collection_id, report.currency, report.horizon_seconds],
        "target": report.target,
        "model_family": report.algorithm,
        "feature_set": report.feature_set_version,
        "baseline": report.baseline,
        "status": report.status,
        "independent_ticks": report.independent_ticks,
        "mature_labels": report.rows,
        "folds": len(report.folds),
        "required_folds": 2,
        "required_train_ticks": p.minimum_train_ticks,
        "required_validation_ticks": p.minimum_validation_ticks,
        "required_train_seconds": p.minimum_train_seconds,
        "required_validation_seconds": p.minimum_validation_seconds,
        "fold_quality": [
            {k: v for k, v in f.items() if k not in ("research",)} for f in report.folds
        ],
        "blockers": sorted(set(blockers)),
        "primary_blocker": blockers[0] if blockers else None,
        "verified_execution_labels": None,
        "execution_target_status": "INSUFFICIENT_EXECUTION_LABELS",
        "calibration": "PARTIAL_quantile_coverage_is_not_probability_calibration",
        "uncertainty": "EMPIRICALLY_GATED"
        if report.status == "SHADOW_VALIDATED"
        else "UNCERTAINTY_UNVALIDATED",
        "champion": "persistence_baseline",
        "candidate_lifecycle": "VALIDATED"
        if report.status == "SHADOW_VALIDATED"
        else "EXPERIMENTAL"
        if report.model_sha256
        else "CANDIDATE",
        "exact_validation_date": None,
    }


def lifecycle_transition(current, requested, report, *, champion=None):
    """Explicit promotion helper; never called automatically by worker or GET API."""
    edges = {
        "CANDIDATE": {"EXPERIMENTAL", "RETIRED"},
        "EXPERIMENTAL": {"VALIDATED", "RETIRED"},
        "VALIDATED": {"CHAMPION", "DEGRADED", "RETIRED"},
        "CHAMPION": {"DEGRADED", "RETIRED"},
        "DEGRADED": {"RETIRED"},
        "RETIRED": set(),
    }
    if requested not in edges.get(current, set()):
        raise ValueError("invalid_model_lifecycle_transition")
    if requested in ("VALIDATED", "CHAMPION"):
        if (
            report.status != "SHADOW_VALIDATED"
            or len(report.folds) != 2
            or not all(f["quality_sufficient"] and f["beats_baseline"] for f in report.folds)
        ):
            raise ValueError("promotion_gates_not_met")
    if champion is not None and requested == "CHAMPION":
        if report.dataset_digest != champion.dataset_digest:
            raise ValueError("champion_comparison_requires_same_validation_dataset")
        if any(
            new["mae_log"] >= old["mae_log"] * (1 - report.policy.minimum_improvement)
            for new, old in zip(report.folds, champion.folds, strict=True)
        ):
            raise ValueError("replacement_practical_improvement_missing")
    return {
        "id": identifier(VERSION, report.id, current, requested),
        "model_id": report.id,
        "from": current,
        "to": requested,
        "policy": VERSION,
        "auto_promoted": False,
    }


def drift_diagnostics(evaluations, policy):
    buckets = defaultdict(list)
    for row in evaluations:
        if row.get("status") != "available":
            continue
        from datetime import datetime

        from app.learning.models import time_block

        tick = time_block(
            datetime.fromisoformat(row["target_at"].replace("Z", "+00:00")), policy.step_seconds
        )
        buckets[tick].append(row)
    times = sorted(buckets)
    if len(times) < 2 * policy.minimum_live_error_ticks:
        return {
            "status": "INSUFFICIENT_DATA",
            "independent_ticks": len(times),
            "required_ticks": 2 * policy.minimum_live_error_ticks,
            "feature_drift": "INSUFFICIENT_DATA",
            "target_drift": "INSUFFICIENT_DATA",
        }
    windows = [
        times[-2 * policy.minimum_live_error_ticks : -policy.minimum_live_error_ticks],
        times[-policy.minimum_live_error_ticks :],
    ]

    def mean(window, key):
        return sum(sum(r[key] for r in buckets[t]) / len(buckets[t]) for t in window) / len(window)

    prior, current = [mean(w, "absolute_log_error") for w in windows]
    base = mean(windows[1], "baseline_absolute_log_error")
    return {
        "status": "DRIFT_WARNING"
        if current > base * policy.maximum_live_error_ratio
        else "NO_EVIDENCE_OF_DRIFT",
        "previous_error": prior,
        "current_error": current,
        "current_baseline_error": base,
        "independent_ticks": len(times),
        "automatic_retraining": False,
        "feature_drift": "UNAVAILABLE_without_comparable_feature_windows",
        "target_drift": "UNAVAILABLE_without_comparable_target_windows",
    }
