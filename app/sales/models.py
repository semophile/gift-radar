"""Immutable sales research inputs. Provider fiat is never a native execution price."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from app.analytics.models import Dataset
from app.domain import Canonical


class SalePolicy(Canonical):
    stale_after_seconds: int = Field(default=900, ge=1, le=86400)
    official_stale_after_seconds: int = Field(default=21600, ge=1, le=604800)
    minimum_sample: int = Field(default=20, ge=3)
    premium_prior_sample: int = Field(default=20, ge=1)


class ExecutionProof(Canonical):
    """An actual read-only receipt, not inferred from stable asks or disappearance."""

    listing_id: str
    receipt_id: str = Field(min_length=1)
    receipt_source: str = Field(min_length=1)
    event_at: AwareDatetime
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    price: Decimal = Field(gt=0, allow_inf_nan=False)
    currency: Literal["TON", "XTR"]
    fixed_price_receipt_verified: bool
    offer_or_auction_excluded: bool
    directly_linked_to_gift_and_listing: bool


class OfficialSaleFact(Canonical):
    id: str
    gift_id: str
    collection_id: str
    event_at: AwareDatetime
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    price_minor: int = Field(ge=0)
    venue: str
    classification: Literal["CONFIRMED_OFFICIAL_SALE"] = "CONFIRMED_OFFICIAL_SALE"
    receipt: ExecutionProof | None = None
    provenance: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def clocks(self):
        if self.event_at > self.observed_at or self.observed_at > self.ingested_at:
            raise ValueError("invalid_official_sale_clocks")
        if self.currency in {"TON", "XTR"}:
            raise ValueError("provider_sale_must_remain_fiat")
        return self


class OwnerFact(Canonical):
    id: str
    gift_id: str
    slug: str
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    owner_changed: bool
    attributes: tuple[dict, ...] = ()


class ProviderFact(Canonical):
    id: str
    gift_id: str
    collection_id: str
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    currency: str
    estimates: dict
    reported_sale_event_at: AwareDatetime | None = None
    reported_sale_price_minor: int | None = None


class SalesDataset(Canonical):
    analytics: Dataset = Field(default_factory=Dataset)
    sales: tuple[OfficialSaleFact, ...] = ()
    owners: tuple[OwnerFact, ...] = ()
    values: tuple[ProviderFact, ...] = ()


class LifecycleEvent(Canonical):
    classification: str
    event_at: AwareDatetime | None
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    evidence_ids: tuple[str, ...]
    native_execution_price: Decimal | None = None
    native_execution_currency: str | None = None
    limitations: tuple[str, ...] = ()


class Lifecycle(Canonical):
    gift_id: str
    listing_id: str
    source_listing_id: str
    slug: str | None
    collection_id: str
    source: str
    currency: str
    attributes: dict[str, str]
    first_seen_at: AwareDatetime
    first_known_at: AwareDatetime
    last_seen_at: AwareDatetime
    listing_price: Decimal | None
    listed_at: AwareDatetime | None
    price_changed_at: AwareDatetime | None
    observed_age_seconds: Decimal
    last_observation_age_seconds: Decimal
    current_listing_state: str
    classifications: tuple[str, ...]
    events: tuple[LifecycleEvent, ...]
    confirmed_sale_ids: tuple[str, ...]
    relisting_count: int
    repricing_count: int
    known_partial_scan: bool
    owner_change_count: int
    official_last_sale_event_at: AwareDatetime | None
    official_last_sale_currency: str | None
    official_last_sale_price_minor: int | None
    ingested_at: AwareDatetime
    limitations: tuple[str, ...]


def known(observed: datetime, ingested: datetime, at: datetime) -> bool:
    return observed <= at and ingested <= at
