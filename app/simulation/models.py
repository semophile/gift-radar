from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, field_validator

from app.analytics.models import Confidence, Currency, Metric, Policy
from app.domain import Canonical

SignalKind = Literal[
    "potentially_underpriced",
    "cross_market_spread",
    "stale_source_warning",
    "suspicious_outlier",
    "insufficient_data",
    "identity_mismatch",
]
FillMode = Literal["optimistic", "conservative", "observed-only", "confirmed-evidence-only"]


class SignalPolicy(Canonical):
    version: str = "ask-signals-v1"
    discount_scale: Decimal = Field(default=Decimal("0.5"), gt=0, le=1)
    minimum_spread_fraction: Decimal = Field(default=Decimal("0.1"), gt=0, le=1)
    unknown_agreement_penalty: Decimal = Field(default=Decimal("0.5"), ge=0, le=1)
    unknown_rarity_penalty: Decimal = Field(default=Decimal("0.75"), ge=0, le=1)
    max_reference_evidence: int = Field(default=30, ge=1, le=200)
    minimum_agreement: Decimal | None = Field(default=None, ge=0, le=1)


class Strategy(Canonical):
    version: str = "paper-ask-backtest-v1"
    analytics: Policy = Field(default_factory=Policy)
    signals: SignalPolicy = Field(default_factory=SignalPolicy)
    fill_mode: FillMode = "observed-only"
    step_seconds: int = Field(default=300, ge=1, le=86400)
    minimum_opportunity_score: Decimal = Field(default=Decimal(5), ge=0, le=100)
    initial_cash: Decimal = Field(default=Decimal(1000), gt=0, allow_inf_nan=False)
    max_positions: int = Field(default=5, ge=1, le=100)
    max_entry_notional: Decimal = Field(default=Decimal(200), gt=0, allow_inf_nan=False)
    minimum_fill_latency_seconds: int = Field(default=1, ge=1, le=3600)
    observed_window_seconds: int = Field(default=60, ge=1, le=86400)
    conservative_window_seconds: int = Field(default=120, ge=1, le=86400)
    order_timeout_seconds: int = Field(default=1200, ge=1, le=86400)
    take_profit_fraction: Decimal = Field(default=Decimal("0.1"), gt=0, le=10)
    stop_loss_fraction: Decimal = Field(default=Decimal("0.1"), gt=0, lt=1)
    max_hold_seconds: int = Field(default=3600, ge=1, le=31 * 86400)
    conservative_price_haircut_bps: Decimal = Field(default=Decimal(100), ge=0, le=5000)
    hypothetical_fee_bps: Decimal | None = Field(default=None, ge=0, le=5000)
    hypothetical_flat_fee: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    max_ticks: int = Field(default=1000, ge=1, le=2000)
    max_signals: int = Field(default=10000, ge=1, le=20000)

    @field_validator("fill_mode", mode="before")
    @classmethod
    def explicit_confirmed_mode(cls, value):
        return "confirmed-evidence-only" if value == "CONFIRMED_EVIDENCE_ONLY" else value


class Evidence(Canonical):
    source: str
    listing_id: str
    source_listing_id: str
    gift_id: str
    number: int
    snapshot_id: str | None
    run_id: str
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    observed_price: Decimal
    identity_verified: bool
    identity_verified_at: AwareDatetime | None
    scan_complete: bool | None
    age_seconds: Decimal
    suspicious_outlier: bool
    basis: str = "canonical_snapshot_and_temporal_verified_mapping"


class OpportunityScore(Canonical):
    value: Decimal | None
    factors: dict[str, Decimal]
    reasons: tuple[str, ...]
    agreement: Metric
    basis: str = "heuristic_opportunity_rank_not_profit_probability"
    calibrated_probability: bool = False


class Freshness(Canonical):
    age_seconds: Decimal | None
    stale: bool | None
    scan_complete: bool | None


class SignalEvent(Canonical):
    id: str
    timestamp: AwareDatetime
    kind: SignalKind
    source: str
    collection_id: str
    currency: Currency
    gift_id: str | None
    listing_id: str | None
    source_listing_id: str | None
    number: int | None
    observed_price: Metric
    reference_price: Metric
    discount_fraction: Metric
    spread_amount: Metric
    confidence: Confidence
    opportunity_score: OpportunityScore | None
    reasons: tuple[str, ...]
    freshness: Freshness
    evidence: tuple[Evidence, ...]
    evidence_available: int | None = None
    evidence_truncated: bool = False
    policy_version: str
    simulation_only: bool = True


class SignalBatch(Canonical):
    as_of: AwareDatetime
    collection_id: str
    currency: Currency
    analytics_policy: Policy
    signal_policy: SignalPolicy
    items: tuple[SignalEvent, ...]
    candidates_available: int
    candidates_checked: int
    candidates_truncated: bool


class Order(Canonical):
    id: str
    signal_id: str
    listing_id: str
    source_listing_id: str
    gift_id: str
    number: int
    source: str
    side: Literal["buy", "sell"]
    created_at: AwareDatetime
    expires_at: AwareDatetime
    limit_ask: Decimal
    state: Literal["pending", "filled", "expired", "rejected"] = "pending"
    filled_at: AwareDatetime | None = None
    reason: str
    trigger_reason: str | None = None
    position_id: str | None = None
    fill_mode: FillMode
    simulation_only: bool = True


class Fill(Canonical):
    at: AwareDatetime
    price: Decimal
    evidence: tuple[Evidence, ...]
    assumptions: tuple[str, ...]
    mode: FillMode
    actual_execution_confirmed: bool = False
    market_execution_evidence_confirmed: bool = False
    confirmation_ids: tuple[str, ...] = ()


class Position(Canonical):
    id: str
    order_id: str
    signal_id: str
    gift_id: str
    number: int
    listing_id: str
    source: str
    currency: Currency
    opened_at: AwareDatetime
    entry_price: Decimal
    closed_at: AwareDatetime | None = None
    exit_price: Decimal | None = None
    state: Literal["open", "closed"] = "open"
    mark_at: AwareDatetime | None = None
    mark_ask_proxy: Decimal | None = None
    gross_realized_pnl_proxy: Decimal | None = None
    gross_unrealized_pnl_proxy: Decimal | None = None
    hypothetical_fees: Decimal | None = None
    hypothetical_net_pnl: Decimal | None = None
    real_net_profit: None = None
    time_in_position_seconds: Decimal = Decimal(0)
    basis: str = "simulated_position_at_observed_ask_proxies"
    pnl_classification: Literal["UNREALIZED", "MARK_TO_MODEL", "EVIDENCE_BACKED_SIMULATED"] = (
        "UNREALIZED"
    )


class Trade(Canonical):
    id: str
    position_id: str
    order_id: str
    signal_id: str
    source: str
    gift_id: str
    currency: Currency
    side: Literal["buy", "sell"]
    timestamp: AwareDatetime
    price: Decimal
    hypothetical_fees: Decimal | None
    fill: Fill
    basis: str = "simulated_ask_fill_not_confirmed_trade"


class EquityPoint(Canonical):
    at: AwareDatetime
    cash_gross: Decimal
    marked_equity_ask_proxy: Decimal | None
    unmarked_positions: int


class BacktestResult(Canonical):
    id: str
    version: str
    collection_id: str
    currency: Currency
    start: AwareDatetime
    end: AwareDatetime
    strategy: Strategy
    dataset_digest: str
    signals: tuple[SignalEvent, ...]
    orders: tuple[Order, ...]
    positions: tuple[Position, ...]
    trades: tuple[Trade, ...]
    equity: tuple[EquityPoint, ...]
    metrics: dict[str, Metric]
    candidate_scans_truncated: bool
    entry_rejections: dict[str, int] = Field(default_factory=dict)
    fill_attempt_rejections: dict[str, int] = Field(default_factory=dict)
    limitations: tuple[str, ...]
    simulation_only: bool = True
    real_execution: bool = False
    pnl_classification: Literal["MARK_TO_MODEL", "EVIDENCE_BACKED_SIMULATED"] = "MARK_TO_MODEL"


class StoredResult(Canonical):
    recorded_at: AwareDatetime
    result: BacktestResult


class ReadPage(Canonical):
    as_of: AwareDatetime
    items: tuple[dict, ...]
    items_available: int
    offset: int
    limit: int
    truncated: bool
    simulation_only: bool = True
