import math
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import catboost

from app.learning.features import future_label
from app.learning.integrity import code_digest
from app.learning.models import (
    FEATURE_SET,
    Evaluation,
    Forecast,
    Frame,
    LearningPolicy,
    ModelReport,
    identifier,
    time_block,
)
from app.learning.training import load, pinball, residuals


def forecast(
    frame: Frame,
    horizon: int,
    bucket: int,
    policy: LearningPolicy,
    report: ModelReport | None = None,
    drifted: bool = False,
    report_recorded_at: datetime | None = None,
) -> Forecast:
    low, center, high = frame.low, frame.median, frame.high
    mode: Literal["persistence_baseline", "experimental_shadow", "validated_shadow"] = (
        "persistence_baseline"
    )
    confidence = frame.confidence
    reasons = ["baseline_is_current_observed_cohort_median", "uncalibrated_forecast_confidence"]
    model_id = None
    eligible = bool(
        report
        and report.model_json
        and report.model_sha256
        and report.status in ("EXPERIMENTAL", "SHADOW_VALIDATED")
        and report.as_of <= frame.as_of
        and report_recorded_at is not None
        and report_recorded_at <= frame.as_of
        and report.trained_until
        and report.trained_until <= frame.as_of
        and (frame.as_of - report.as_of).total_seconds() <= policy.max_model_age_seconds
        and report.collection_id == frame.collection_id
        and report.currency == frame.currency
        and report.horizon_seconds == horizon
        and report.policy.version == policy.version
        and report.feature_set_version == frame.feature_set_version == FEATURE_SET
        and report.research.get("code_digest") == code_digest()
        and report.policy.analytics == policy.analytics
        and report.library_version == catboost.__version__
        and frame.cohort.key in report.categories
        and not drifted
    )
    if eligible and report is not None:
        model = load(report.model_json or "", report.model_sha256 or "")
        values = residuals(model, [list(frame.features)])[0]
        low, center, high = (frame.median * Decimal(str(math.exp(v))) for v in values)
        mode = "validated_shadow" if report.status == "SHADOW_VALIDATED" else "experimental_shadow"
        model_id = report.id
        if mode == "experimental_shadow":
            confidence = min(confidence, Decimal(".15"))
            reasons.append("insufficient_out_of_sample_history_experimental_only")
    else:
        reasons.append("model_unavailable_stale_incompatible_unseen_cohort_or_drifted")
    if frame.partial:
        reasons.append("partial_scan_no_full_market_claim")
    if drifted:
        reasons.append("recent_model_errors_worse_than_persistence_baseline")
    return Forecast(
        id=identifier(
            "forecast",
            policy.version,
            frame.collection_id,
            frame.currency,
            horizon,
            bucket,
            frame.cohort.key,
        ),
        collection_id=frame.collection_id,
        currency=frame.currency,
        horizon_seconds=horizon,
        as_of=frame.as_of,
        target_at=frame.as_of + timedelta(seconds=horizon),
        cohort=frame.cohort,
        baseline=frame.median,
        low=low,
        median=center,
        high=high,
        mode=mode,
        model_id=model_id,
        model_available_at=report_recorded_at if model_id else None,
        frame=frame,
        confidence=confidence,
        reasons=tuple(reasons),
    )


def evaluate(value: Forecast, follow: Frame | None, at: datetime) -> Evaluation:
    if at < value.target_at:
        raise ValueError("forecast_not_matured")
    valid, reason = future_label(value.frame, follow)
    common: dict[str, Any] = dict(
        id=identifier("evaluation", value.id),
        forecast_id=value.id,
        collection_id=value.collection_id,
        currency=value.currency,
        horizon_seconds=value.horizon_seconds,
        as_of=at,
        target_at=value.target_at,
        model_id=value.model_id,
    )
    if not valid or follow is None:
        return Evaluation(**common, status="unavailable", reason=reason)
    if (
        follow.as_of != value.target_at
        or follow.collection_id != value.collection_id
        or follow.currency != value.currency
        or follow.cohort != value.cohort
    ):
        raise ValueError("evaluation_target_scope_mismatch")
    actual = math.log(float(follow.median / value.baseline))
    values = [math.log(float(p / value.baseline)) for p in (value.low, value.median, value.high)]
    return Evaluation(
        **common,
        status="available",
        label=follow.median,
        absolute_log_error=abs(actual - values[1]),
        baseline_absolute_log_error=abs(actual),
        interval_hit=value.low <= follow.median <= value.high,
        pinball_loss=sum(
            pinball(actual, p, q) for p, q in zip(values, (0.1, 0.5, 0.9), strict=True)
        )
        / 3,
        label_snapshot_ids=follow.snapshot_ids,
        label_run_ids=follow.run_ids,
    )


def drift(rows: list[dict], model_id: str, policy: LearningPolicy) -> bool:
    # One statistic per forecast time: many overlapping cohorts don't create 24 independent tests.
    blocks: dict[datetime, list[tuple[float, float]]] = {}
    for r in rows:
        if r.get("model_id") != model_id or r.get("status") != "available":
            continue
        timestamp = datetime.fromisoformat(r["target_at"].replace("Z", "+00:00"))
        blocks.setdefault(time_block(timestamp, policy.step_seconds), []).append(
            (r["absolute_log_error"], r["baseline_absolute_log_error"])
        )
    recent = [blocks[t] for t in sorted(blocks)[-policy.minimum_live_error_ticks :]]
    if len(recent) < policy.minimum_live_error_ticks:
        return False
    error = sum(sum(p[0] for p in block) / len(block) for block in recent)
    baseline = sum(sum(p[1] for p in block) / len(block) for block in recent)
    return error > baseline * policy.maximum_live_error_ratio
