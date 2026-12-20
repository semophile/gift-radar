from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from app.analytics.models import Policy
from app.domain import Canonical

VERSION = "flip-intelligence-v2-research-watch"


class FlipPolicy(Canonical):
    version: str = VERSION
    analytics: Policy = Field(default_factory=Policy)
    comparable_version: str = "recency-evidence-tiers-v1"
    half_life_days: int = Field(default=30, ge=1, le=90)
    lookback_days: int = Field(default=90, ge=1, le=180)
    max_evidence_rows: int = Field(default=2000, ge=10, le=5000)
    max_candidates: int = Field(default=20, ge=1, le=100)
    outcome_seconds: int = Field(default=86400, ge=3600)
    hypothetical_fee_fraction: Decimal | None = Field(default=None, ge=0, le=1)
    hypothetical_flat_cost: Decimal | None = Field(default=None, ge=0)
    fee_policy_version: str = "unknown-costs-v1"


class SaleFact(Canonical):
    evidence_id: str
    logical_id: str
    gift_id: str | None
    collection_id: str | None = None
    source: str
    event_at: AwareDatetime
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    identity_known_at: AwareDatetime | None = None
    currency: str | None = None
    price: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    evidence_type: Literal["provider_claim", "execution", "transfer", "unavailable"]
    execution_price_verified: bool = False
    attributes: dict[str, str] = Field(default_factory=dict)
    attributes_known_at: AwareDatetime | None = None
    buyer_fingerprint: str | None = None
    seller_fingerprint: str | None = None
    verification_status: str | None = None

    @model_validator(mode="after")
    def clocks(self):
        if self.event_at > self.observed_at or self.observed_at > self.ingested_at:
            raise ValueError("invalid_sale_evidence_clocks")
        if self.execution_price_verified and (
            self.evidence_type != "execution" or self.price is None or self.currency is None
        ):
            raise ValueError("verified_price_requires_execution_amount_currency")
        return self

    def available(self, at: datetime) -> bool:
        return max(self.observed_at, self.ingested_at) <= at


class VisualFact(Canonical):
    gift_id: str
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    image_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    image_source_evidence_id: str
    feature_version: str = "rgb-hsv-histogram-v1"
    embedding_model: str = "deterministic-color-histogram-not-semantic-encoder"
    embedding_version: str = "h16-s8-v8-v1"
    vector: tuple[float, ...]
    features: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def finite_vector(self):
        import math

        if self.ingested_at < self.observed_at or not self.vector or len(self.vector) > 2048:
            raise ValueError("invalid_visual_fact")
        if not all(math.isfinite(v) for v in self.vector) or not any(self.vector):
            raise ValueError("invalid_visual_vector")
        return self
