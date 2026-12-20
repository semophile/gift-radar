from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field

from app.domain import Canonical

Currency = Literal["TON", "XTR"]
Kind = Literal["model", "backdrop", "symbol"]
SOURCES = ("portals", "tonnel", "telegram")
# Optional sources join expected coverage only after their facts are known at the cutoff.
ALL_SOURCES = (*SOURCES, "getgems")


class AnalyticsCapacityError(RuntimeError):
    """Refuse oversized calculations instead of silently sampling the market."""


class Policy(Canonical):
    version: str = "observed-asks-v2-robust"
    stale_after_seconds: int = Field(default=900, ge=1, le=86400)
    max_source_skew_seconds: int = Field(default=300, ge=1, le=86400)
    sample_target: int = Field(default=10, ge=1)
    minimum_comparables: int = Field(default=3, ge=2)
    partial_factor: Decimal = Field(default=Decimal("0.5"), gt=0, le=1)
    confidence_cap: Decimal = Field(default=Decimal("0.85"), gt=0, le=1)
    rarity_tolerance_permille: int = Field(default=2, ge=0, le=1000)
    anomaly_discount_fraction: Decimal = Field(default=Decimal("0.20"), gt=0, lt=1)
    anomaly_min_confidence: Decimal = Field(default=Decimal("0.10"), ge=0, le=1)
    max_anomaly_candidates: int = Field(default=200, ge=1, le=1000)
    outlier_minimum_gifts: int = Field(default=3, ge=3)
    outlier_mad_multiplier: Decimal = Field(default=Decimal(6), ge=1)
    outlier_iqr_multiplier: Decimal = Field(default=Decimal(3), ge=1)
    outlier_relative_floor: Decimal = Field(default=Decimal("0.5"), gt=0, le=2)
    outlier_max_excluded_fraction: Decimal = Field(default=Decimal("0.4"), gt=0, lt=Decimal("0.5"))


class QuoteFact(Canonical):
    listing_id: str
    source_listing_id: str
    gift_id: str
    collection_id: str
    number: int
    source: str
    currency: Currency
    status: str
    price: Decimal | None = Field(ge=0, allow_inf_nan=False)
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    listed_at: AwareDatetime | None = None
    run_id: str
    identity_verified: bool
    identity_verified_at: AwareDatetime | None = None
    snapshot_id: str | None = None


class AttributeFact(Canonical):
    gift_id: str
    source: str
    kind: Kind
    name: str
    rarity_permille: int | None = Field(ge=0, le=1000)
    observed_at: AwareDatetime
    ingested_at: AwareDatetime


class ScanFact(Canonical):
    collection_id: str
    source: str
    currency: str
    run_id: str
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    complete: bool


class Dataset(Canonical):
    quotes: tuple[QuoteFact, ...] = ()
    attributes: tuple[AttributeFact, ...] = ()
    scans: tuple[ScanFact, ...] = ()


class Filters(Canonical):
    gift_id: str | None = None
    model: str | None = None
    backdrop: str | None = None
    symbol: str | None = None


class Confidence(Canonical):
    score: Decimal = Field(ge=0, le=1)
    basis: str = "data_quality_proxy"
    calibrated_probability: bool = False
    factors: dict[str, Decimal] = Field(default_factory=dict)
    reasons: tuple[str, ...] = ()


class Metric(Canonical):
    value: Decimal | int | None
    unit: str
    status: Literal["available", "unavailable"]
    basis: str
    confidence: Confidence
    reason: str | None = None


class AttributeValue(Canonical):
    name: str
    rarity_permille: int | None


class Outlier(Canonical):
    listing_id: str
    source_listing_id: str
    source: str
    observed_price: Decimal
    reference_median: Decimal
    mad: Decimal
    iqr: Decimal
    lower_fence: Decimal
    upper_fence: Decimal
    reasons: tuple[str, ...]
    suspicious: bool = True
    basis: str = "ask_outlier_heuristic_not_fraud_proof"


class Ask(Canonical):
    listing_id: str
    source_listing_id: str
    gift_id: str
    number: int
    source: str
    price: Metric
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    listed_at: AwareDatetime | None
    age_seconds: Decimal
    stale: bool
    identity_verified: bool
    carried_from_previous_scan: bool
    attributes: dict[str, AttributeValue]
    suspicious_outlier: bool = False


class SourceSummary(Canonical):
    source: str
    status: Literal["available", "stale", "missing", "no_fresh_listings"]
    complete: bool | None
    latest_scan_at: AwareDatetime | None
    observed_count: Metric
    fresh_count: Metric
    stale_count: Metric
    floor: Metric
    best_ask: Ask | None


class GroupFloor(Canonical):
    group: str
    key: str
    floor: Metric
    observed_count: Metric


class Current(Canonical):
    version: str
    as_of: AwareDatetime
    collection_id: str
    currency: Currency
    filters: Filters
    policy: Policy
    market_complete: bool = False
    floor: Metric
    median_ask_proxy: Metric
    listing_count_observed: Metric
    unique_gifts_observed: Metric
    stale_listing_count: Metric
    dispersion_stddev: Metric
    dispersion_cv: Metric
    robust_floor_proxy: Metric
    robust_median_ask_proxy: Metric
    ask_q25: Metric
    ask_q75: Metric
    ask_mad: Metric
    ask_iqr: Metric
    outliers: tuple[Outlier, ...]
    sources: tuple[SourceSummary, ...]
    gift_floors: tuple[GroupFloor, ...]
    attribute_floors: tuple[GroupFloor, ...]
    unknown: dict[str, Metric]
    warnings: tuple[str, ...]


class Spread(Canonical):
    left_source: str
    right_source: str
    left_ask: Metric
    right_ask: Metric
    difference: Metric
    relative_difference: Metric
    observation_skew_seconds: Decimal | None
    same_gift: bool
    basis: str = "observed_ask_comparison_not_executable_arbitrage"


class Comparison(Canonical):
    current: Current
    spreads: tuple[Spread, ...]


class HistoryPoint(Canonical):
    at: AwareDatetime
    origin: Literal["scan", "boundary", "observation", "attribute", "stale_expiry"]
    floor: Metric


class WindowMetrics(Canonical):
    seconds: int
    baseline_at: AwareDatetime
    price_change: Metric
    relative_change: Metric
    volatility_proxy: Metric
    observed_scan_count: int


class HistorySeries(Canonical):
    source: str
    points: tuple[HistoryPoint, ...]
    points_available: int
    truncated: bool
    windows: tuple[WindowMetrics, ...]


class History(Canonical):
    version: str
    as_of: AwareDatetime
    start: AwareDatetime
    collection_id: str
    currency: Currency
    filters: Filters
    policy: Policy
    series: tuple[HistorySeries, ...]
    basis: str = "fresh_carried_observations_at_scan_availability_times"


class Comparable(Canonical):
    gift_id: str
    source: str
    source_listing_id: str
    ask: Metric
    matched_attributes: tuple[str, ...]


class ComparableResult(Canonical):
    version: str
    policy: Policy
    as_of: AwareDatetime
    target: Ask
    level: str
    comparables: tuple[Comparable, ...]
    estimate_ask_proxy: Metric
    discount_fraction_proxy: Metric
    attribute_premium_ratio_proxy: Metric
    rarity_matched_ask_proxy: Metric
    rarity_comparable_count: int
    calibrated_rarity_premium: Metric
    outliers: tuple[Outlier, ...]
    comparable_count_raw: int
    robust_mad: Metric
    robust_iqr: Metric
    basis: str = "unique_other_gifts_best_observed_ask_not_fair_value"
    attribute_match_basis: str = "normalized_labels_within_verified_collection"


class Anomaly(Canonical):
    target: Ask
    reference_ask_proxy: Metric
    discount_fraction_proxy: Metric
    comparable_count: int
    comparable_level: str
    kind: str = "potential_underpriced_ask_proxy"
    actionable: bool = False
    expected_profit: Metric


class Opportunities(Canonical):
    as_of: AwareDatetime
    collection_id: str
    currency: Currency
    policy: Policy
    anomalies: tuple[Anomaly, ...]
    candidates_checked: int
    candidates_available: int
    candidates_truncated: bool
    matches_available: int
    truncated: bool
    limitations: tuple[str, ...]


class ListingPage(Canonical):
    as_of: AwareDatetime
    collection_id: str
    currency: Currency
    policy: Policy
    items: tuple[Ask, ...]
    observed_count: int
    offset: int
    limit: int
    truncated: bool
    basis: str = "observed_listings_not_full_market"


def available_at(observed: datetime, ingested: datetime) -> datetime:
    return max(observed, ingested)
