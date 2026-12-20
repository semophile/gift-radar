import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import AwareDatetime, Field, model_validator

from app.analytics.models import Currency, Policy
from app.domain import Canonical

VERSION = "ask-learning-v2-getgems"
TARGET = "future_robust_unique_gift_cohort_ask_median_proxy"
FEATURE_SET = "cohort-ask-features-v2"
LABEL_POLICY = "future-observed-cohort-with-knowledge-clock-v1"
EXECUTION_POLICY = "production-execution-policy-unchanged-tonapi-shadow-excluded-v1"
LIMITATIONS = (
    "asks_not_confirmed_sales",
    "not_profit_or_sale_probability",
    "partial_market_coverage_and_changing_cohort_composition",
    "fees_fx_fills_and_execution_unknown",
    "quantile_band_requires_empirical_validation",
    "experimental_models_do_not_change_trading_thresholds",
    "evaluation_conditional_on_future_cohort_availability",
)


def identifier(*parts: object) -> str:
    return str(uuid5(NAMESPACE_URL, "gift-radar-learning:" + ":".join(map(str, parts))))


def time_block(at: datetime, seconds: int) -> datetime:
    """Count a fixed UTC sampling bucket once, even if scopes run seconds apart."""
    return datetime.fromtimestamp(int(at.timestamp()) // seconds * seconds, UTC)


class LearningPolicy(Canonical):
    version: str = VERSION
    horizons: tuple[int, ...] = (3600, 21600, 86400)
    step_seconds: int = Field(default=3600, ge=60, le=86400)
    lookback_days: int = Field(default=21, ge=1, le=90)
    minimum_cohort_gifts: int = Field(default=3, ge=3)
    minimum_train_rows: int = Field(default=200, ge=20)
    minimum_validation_rows: int = Field(default=50, ge=5)
    minimum_train_ticks: int = Field(default=100, ge=3)
    minimum_validation_ticks: int = Field(default=24, ge=2)
    minimum_train_seconds: int = Field(default=7 * 86400, ge=1)
    minimum_validation_seconds: int = Field(default=2 * 86400, ge=1)
    minimum_improvement: float = Field(default=0.05, ge=0, lt=1)
    minimum_interval_coverage: float = Field(default=0.70, ge=0, le=1)
    max_model_age_seconds: int = Field(default=3 * 86400, ge=3600)
    maximum_live_error_ratio: float = Field(default=1.25, gt=1)
    minimum_live_error_ticks: int = Field(default=24, ge=3)
    max_rows: int = Field(default=100000, ge=100, le=100000)
    max_ticks: int = Field(default=1000, ge=3, le=2500)
    max_cohorts: int = Field(default=500, ge=1, le=2000)
    iterations: int = Field(default=200, ge=10, le=1000)
    depth: int = Field(default=5, ge=2, le=8)
    analytics: Policy = Field(default_factory=Policy)

    @model_validator(mode="after")
    def bounded_horizons(self):
        if (
            not self.horizons
            or len(self.horizons) > 3
            or len(set(self.horizons)) != len(self.horizons)
        ):
            raise ValueError("one_to_three_unique_horizons_required")
        if any(h < 60 or h > 7 * 86400 for h in self.horizons):
            raise ValueError("invalid_forecast_horizon")
        return self


class Cohort(Canonical):
    kind: Literal["collection", "model", "backdrop", "symbol", "attributes"]
    labels: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        # Length-safe encoding, not delimiter concatenation of arbitrary labels.
        return self.model_dump_json()


class Frame(Canonical):
    feature_set_version: str = FEATURE_SET
    collection_id: str
    currency: Currency
    cohort: Cohort
    as_of: AwareDatetime
    median: Decimal = Field(gt=0)
    low: Decimal = Field(gt=0)
    high: Decimal = Field(gt=0)
    features: tuple[str | float, ...]
    confidence: Decimal = Field(ge=0, le=1)
    unique_gifts: int
    sources: tuple[str, ...]
    partial: bool
    snapshot_ids: tuple[str, ...]
    run_ids: tuple[str, ...]
    latest_observed_at: AwareDatetime
    outlier_count: int
    excluded_snapshot_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def finite_features(self):
        if any(isinstance(value, float) and not math.isfinite(value) for value in self.features):
            raise ValueError("nonfinite_learning_feature")
        return self


class Example(Canonical):
    frame: Frame
    target_at: AwareDatetime
    label_available_at: AwareDatetime
    label: Decimal = Field(gt=0)
    label_snapshot_ids: tuple[str, ...]
    label_run_ids: tuple[str, ...]
    weight: float = Field(gt=0, le=1)
    origin: Literal["historical_bootstrap", "recorded_forecast"] = "historical_bootstrap"

    @model_validator(mode="after")
    def chronology(self):
        if not self.frame.as_of < self.target_at <= self.label_available_at:
            raise ValueError("future_label_must_follow_features")
        return self


class ModelReport(Canonical):
    feature_set_version: str = FEATURE_SET
    label_policy_version: str = LABEL_POLICY
    execution_evidence_policy_version: str = EXECUTION_POLICY
    algorithm: str = "catboost_cpu_multi_quantile"
    baseline: str = "persistence_observed_cohort_median"
    research: dict[str, Any] = Field(default_factory=dict)
    id: str
    version: str = VERSION
    collection_id: str
    currency: Currency
    horizon_seconds: int
    as_of: AwareDatetime
    status: Literal["INSUFFICIENT_HISTORY", "EXPERIMENTAL", "REJECTED", "SHADOW_VALIDATED"]
    target: str = TARGET
    dataset_digest: str
    policy: LearningPolicy
    rows: int
    independent_ticks: int
    reasons: tuple[str, ...]
    diagnostics: dict[str, int | float | str]
    folds: tuple[dict[str, Any], ...] = ()
    model_json: str | None = None
    model_sha256: str | None = None
    library_version: str | None = None
    trained_until: AwareDatetime | None = None
    categories: tuple[str, ...] = ()
    limitations: tuple[str, ...] = LIMITATIONS
    trading_policy_changed: bool = False


class Forecast(Canonical):
    feature_set_version: str = FEATURE_SET
    label_policy_version: str = LABEL_POLICY
    execution_evidence_policy_version: str = EXECUTION_POLICY
    id: str
    version: str = VERSION
    collection_id: str
    currency: Currency
    horizon_seconds: int
    as_of: AwareDatetime
    target_at: AwareDatetime
    cohort: Cohort
    baseline: Decimal
    low: Decimal
    median: Decimal
    high: Decimal
    mode: Literal["persistence_baseline", "experimental_shadow", "validated_shadow"]
    model_id: str | None
    model_available_at: AwareDatetime | None = None
    frame: Frame
    confidence: Decimal
    reasons: tuple[str, ...]
    target: str = TARGET
    calibrated_probability: bool = False
    actionable: bool = False
    limitations: tuple[str, ...] = LIMITATIONS


class Evaluation(Canonical):
    id: str
    forecast_id: str
    collection_id: str
    currency: Currency
    horizon_seconds: int
    as_of: AwareDatetime
    target_at: AwareDatetime
    model_id: str | None
    status: Literal["available", "unavailable"]
    label: Decimal | None = None
    absolute_log_error: float | None = None
    baseline_absolute_log_error: float | None = None
    interval_hit: bool | None = None
    pinball_loss: float | None = None
    label_snapshot_ids: tuple[str, ...] = ()
    label_run_ids: tuple[str, ...] = ()
    reason: str | None = None
    basis: str = TARGET
