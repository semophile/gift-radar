"""Frozen research inputs. Discrete active snapshots never prove a negative label."""

import math
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from app.domain import Canonical

HORIZONS = (3600, 21600, 86400, 259200, 604800)
LIMITATIONS = (
    "sparse_last_sale_feed_not_complete_transaction_history",
    "partial_discrete_scans_cannot_prove_continuous_listing_availability",
    "probabilities_conditional_on_verified_label_coverage",
    "gift_sale_is_not_proof_of_execution_of_the_observed_listing",
    "native_execution_prices_fees_fx_and_profit_unknown",
    "single_chronological_holdout_not_multiple_independent_regimes",
    "informative_censoring_can_bias_survival_estimates",
    "shadow_only_existing_ask_model_and_trading_thresholds_unchanged",
)


class ResearchEpisode(Canonical):
    id: str
    gift_id: str
    listing_id: str
    collection_id: str
    currency: str
    source: str
    as_of: AwareDatetime
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    identity_verified: bool = False
    baseline_snapshot_id: str | None = None
    baseline_observed_at: AwareDatetime | None = None
    baseline_ingested_at: AwareDatetime | None = None
    baseline_last_sale_at: AwareDatetime | None = None
    # All values are frozen as-of features, never recomputed from today's projections.
    categories: tuple[str, ...] = ("unknown", "unknown", "unknown", "unknown")
    numeric_features: tuple[float | None, ...] = (None,) * 8
    partial: bool = True
    stale: bool = False

    @model_validator(mode="after")
    def feature_clocks(self):
        if max(self.observed_at, self.ingested_at) > self.as_of:
            raise ValueError("feature_knowledge_after_prediction_time")
        if len(self.categories) != 4 or len(self.numeric_features) != 8:
            raise ValueError("frozen_feature_schema_mismatch")
        if any(value is not None and not math.isfinite(value) for value in self.numeric_features):
            raise ValueError("nonfinite_features")
        if self.baseline_snapshot_id is not None:
            if self.baseline_observed_at is None or self.baseline_ingested_at is None:
                raise ValueError("baseline_clocks_required")
            if max(self.baseline_observed_at, self.baseline_ingested_at) > self.as_of:
                raise ValueError("historical_backfill_not_known_at_feature_time")
            if (
                self.baseline_last_sale_at is not None
                and self.baseline_last_sale_at > self.baseline_observed_at
            ):
                raise ValueError("baseline_sale_event_after_observation")
        return self


class OutcomeFact(Canonical):
    id: str
    gift_id: str
    event_at: AwareDatetime
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    classification: Literal[
        "CONFIRMED_OFFICIAL_SALE",
        "HISTORICAL_LAST_SALE",
        "OWNER_CHANGED",
        "UNLISTED_AMBIGUOUS",
        "RELISTED",
        "TRANSFER",
    ]
    baseline_observed_at: AwareDatetime | None = None
    prior_last_sale_at: AwareDatetime | None = None
    first_event_in_episode_proven: bool = False
    first_event_proof_id: str | None = None

    @model_validator(mode="after")
    def event_clocks(self):
        if self.event_at > self.observed_at or self.observed_at > self.ingested_at:
            raise ValueError("incoherent_outcome_clocks")
        if self.classification == "CONFIRMED_OFFICIAL_SALE":
            if self.baseline_observed_at is None or self.event_at <= self.baseline_observed_at:
                raise ValueError("new_sale_requires_prior_observation_baseline")
            if self.prior_last_sale_at and self.event_at <= self.prior_last_sale_at:
                raise ValueError("old_last_sale_not_new_transition")
        if self.first_event_in_episode_proven and not self.first_event_proof_id:
            raise ValueError("first_episode_event_requires_explicit_proof")
        return self


class ContinuityProof(Canonical):
    """No existing partial polling source supplies the continuous contract below."""

    id: str
    gift_id: str
    listing_id: str
    from_at: AwareDatetime
    until_at: AwareDatetime
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    kind: Literal["continuous_active_source_contract", "discrete_snapshot"]
    contract_evidence_id: str | None = None

    @model_validator(mode="after")
    def clocks(self):
        if not self.from_at < self.until_at <= self.observed_at <= self.ingested_at:
            raise ValueError("incoherent_continuity_clocks")
        if self.kind == "continuous_active_source_contract" and not self.contract_evidence_id:
            raise ValueError("continuous_contract_requires_provenance")
        return self


class SaleResearchDataset(Canonical):
    episodes: tuple[ResearchEpisode, ...] = ()
    outcomes: tuple[OutcomeFact, ...] = ()
    continuity: tuple[ContinuityProof, ...] = ()
    coverage: str = "partial"


class SaleResearchPolicy(Canonical):
    version: str = "sale-shadow-research-v1"
    horizons: tuple[int, ...] = HORIZONS
    max_rows: int = Field(default=50000, ge=1, le=100000)
    minimum_train_rows: int = Field(default=500, ge=100)
    minimum_calibration_rows: int = Field(default=1000, ge=1000)
    minimum_validation_rows: int = Field(default=300, ge=100)
    minimum_class_count: int = Field(default=50, ge=20)
    minimum_train_seconds: int = Field(default=7 * 86400, ge=86400)
    minimum_calibration_seconds: int = Field(default=2 * 86400, ge=86400)
    minimum_validation_seconds: int = Field(default=2 * 86400, ge=86400)
    minimum_bin_count: int = Field(default=30, ge=20)
    maximum_calibration_error: float = Field(default=0.08, gt=0, le=0.2)
    minimum_brier_improvement: float = Field(default=0.05, gt=0, le=0.5)
    high_confidence_threshold: float = Field(default=0.7, ge=0.5, lt=1)
    iterations: int = Field(default=100, ge=10, le=200)
    depth: int = Field(default=4, ge=2, le=6)

    @model_validator(mode="after")
    def bounded_targets(self):
        if not self.horizons or len(set(self.horizons)) != len(self.horizons):
            raise ValueError("unique_nonempty_horizons_required")
        if any(h not in HORIZONS for h in self.horizons):
            raise ValueError("unsupported_sale_horizon")
        return self


class SaleResearchReport(Canonical):
    version: str = "sale-shadow-research-v1"
    collection_id: str
    currency: str
    as_of: AwareDatetime
    status: Literal["INSUFFICIENT_HISTORY", "EXPERIMENTAL", "SHADOW_VALIDATED"]
    dataset_digest: str
    horizons: tuple[dict, ...]
    survival: dict
    probability: None = None
    calibrated: bool = False
    shadow_only: bool = True
    thresholds_changed: bool = False
    ask_model_replaced: bool = False
    limitations: tuple[str, ...] = LIMITATIONS
