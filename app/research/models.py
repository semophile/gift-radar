from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from app.analytics.models import Currency, Metric
from app.domain import Canonical
from app.simulation.models import Strategy


class SufficiencyRules(Canonical):
    version: str = "planning-sufficiency-v1"
    minimum_window_seconds: int = Field(default=7 * 86400, ge=1)
    minimum_observations: int = Field(default=1000, ge=1)
    minimum_runs: int = Field(default=100, ge=1)
    minimum_unique_gifts: int = Field(default=30, ge=1)
    maximum_stale_ratio: Decimal = Field(default=Decimal("0.2"), ge=0, lt=1)
    minimum_agreement_coverage: Decimal = Field(default=Decimal("0.2"), gt=0, le=1)
    minimum_closed_outcomes: int = Field(default=30, ge=1)


class ResearchPolicy(Canonical):
    version: str = "ask-research-v1"
    step_seconds: int = Field(default=300, ge=1, le=86400)
    max_ticks_per_period: int = Field(default=250, ge=2, le=2000)
    max_variants: int = Field(default=25, ge=1, le=100)
    max_work: int = Field(default=60_000_000, ge=1, le=200_000_000)
    rules: SufficiencyRules = Field(default_factory=SufficiencyRules)


class Variant(Canonical):
    name: str = Field(min_length=1, max_length=64)
    changed_parameter: str
    strategy: Strategy


class Distribution(Canonical):
    count: int
    missing: int
    minimum: Decimal | None
    maximum: Decimal | None
    median: Decimal | None
    p10: Decimal | None
    p25: Decimal | None
    p75: Decimal | None
    p90: Decimal | None
    mad: Decimal | None
    iqr: Decimal | None
    basis: str = "listing_tick_samples_not_independent_outcomes"


class Diagnostics(Canonical):
    start: AwareDatetime
    end: AwareDatetime
    ticks: int
    candidates_checked: int
    candidate_scan_truncated: bool
    funnel: dict[str, int]
    first_rejections: dict[str, int]
    unknown_counts: dict[str, int]
    signal_counts: dict[str, int]
    fill_rejections: dict[str, int]
    distributions: dict[str, Distribution]
    stale_ratio: Decimal | None
    outlier_frequency: Decimal | None
    agreement_coverage: Decimal | None
    score_rejection_examples: tuple[dict, ...] = ()
    basis: str = "first_failed_gate_per_listing_tick_carried_quotes_can_repeat"


class Sufficiency(Canonical):
    status: Literal["SUFFICIENT_FOR_PROXY_RESEARCH", "INSUFFICIENT_HISTORY"]
    score: Decimal
    criteria: dict[str, bool]
    measurements: dict[str, Decimal | int | None]
    additional_observations: int
    minimum_additional_seconds: int
    suggested_days: Decimal
    assumptions: tuple[str, ...]
    rules: SufficiencyRules
    basis: str = "heuristic_data_sufficiency_not_statistical_power_or_profit_probability"


class Trial(Canonical):
    variant: Variant
    diagnostics: Diagnostics
    signals: int
    intents: int
    hypothetical_fills: int
    exits: int
    open_positions: int
    paper_metrics: dict[str, Metric]
    simulation_digest: str


class WalkForward(Canonical):
    calibration_start: AwareDatetime
    calibration_end: AwareDatetime
    validation_start: AwareDatetime
    validation_end: AwareDatetime
    selection_status: Literal["CALIBRATION_SELECTED", "INSUFFICIENT_HISTORY"]
    selected_variant: str | None
    evaluated_variant: str
    selection_objective: str
    calibration_sufficiency: Sufficiency
    validation_sufficiency: Sufficiency
    validation: Trial
    parameter_stability: dict[str, Distribution]
    parameter_stability_status: str
    parameters_applied_to_live_collectors: bool = False


class ResearchResult(Canonical):
    id: str
    version: str
    collection_id: str
    currency: Currency
    start: AwareDatetime
    split: AwareDatetime
    end: AwareDatetime
    dataset_digest: str
    policy: ResearchPolicy
    baseline_strategy: Strategy
    sweep_design: str = "predeclared_one_factor_at_a_time_calibration_only"
    calibration_trials: tuple[Trial, ...]
    full_history_baseline: Trial
    walk_forward: WalkForward
    history_sufficient: bool
    status: Literal["SUFFICIENT_FOR_PROXY_RESEARCH", "INSUFFICIENT_HISTORY"]
    additional_collection_days: Decimal
    limitations: tuple[str, ...]
    simulation_only: bool = True
    production_thresholds_changed: bool = False

    @model_validator(mode="after")
    def chronological(self):
        if not self.start < self.split < self.end:
            raise ValueError("strict_chronological_split_required")
        return self
