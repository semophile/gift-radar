from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, model_validator


def utcnow() -> datetime:
    return datetime.now(UTC)


class Canonical(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Collection(Canonical):
    id: str
    name: str


class GiftIdentity(Canonical):
    source: str
    source_gift_id: str
    telegram_slug: str | None = None
    gift_id: str | None = None  # unique collectible ID, not base collection ID
    collection_id: str
    collection: str
    number: int = Field(gt=0)
    collection_verified: bool = False

    @property
    def canonical_key(self) -> str:
        if self.telegram_slug:
            return f"telegram:slug:{self.telegram_slug.lower()}"
        if self.gift_id:
            return f"telegram:id:{self.gift_id}"
        if self.collection_verified:
            return f"telegram:collection:{self.collection_id}:number:{self.number}"
        return f"source:{self.source}:{self.source_gift_id}"


class Attribute(Canonical):
    kind: Literal["model", "backdrop", "symbol"]
    source_id: str
    name: str
    rarity_permille: int | None = Field(default=None, ge=0, le=1000)


class ListingObservation(Canonical):
    identity: GiftIdentity
    source_listing_id: str
    attributes: tuple[Attribute, ...] = ()
    currency: Literal["TON", "XTR"]
    raw_price: Decimal = Field(ge=0, allow_inf_nan=False)
    price: Decimal = Field(ge=0, allow_inf_nan=False)
    price_ton: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    price_usd: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    observed_at: AwareDatetime
    listed_at: AwareDatetime | None = None
    seller: str | None = None
    listing_url: str | None = None
    provenance: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def coherent_currency(self):
        if self.currency == "TON" and self.price_ton != self.price:
            raise ValueError("TON price must equal price_ton")
        if self.currency == "XTR" and self.price_ton is not None:
            raise ValueError("XTR conversion requires a separately evidenced FX observation")
        return self


class ListingBatch(Canonical):
    source: str
    collection_id: str
    observed_at: AwareDatetime
    listings: tuple[ListingObservation, ...]
    complete: bool = False
    quality: dict[str, int | str] = Field(default_factory=dict)
    # Pagination is not an atomic marketplace snapshot; absence remains uncertain.

    @model_validator(mode="after")
    def scope_matches(self):
        for item in self.listings:
            if (
                item.identity.source != self.source
                or item.identity.collection_id != self.collection_id
            ):
                raise ValueError("Batch scope mismatch")
            if item.observed_at > self.observed_at:
                raise ValueError("Batch ends before observation")
        return self


class ProviderReportedLastSale(Canonical):
    """Provider claim, not a transaction receipt or a complete sales-history feed."""

    occurred_at: AwareDatetime
    price_minor: StrictInt = Field(ge=0, le=2**63 - 1)
    # A missing/false Fragment flag only proves 'not Fragment', not another venue.
    venue: Literal["fragment", "not_fragment"]


class ProviderGiftValue(Canonical):
    """Sanitized provider estimates. Fiat amounts stay in their original minor units."""

    source: Literal["telegram"] = "telegram"
    telegram_slug: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$", max_length=256)
    observed_at: AwareDatetime
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    value_minor: StrictInt = Field(ge=0, le=2**63 - 1)
    value_is_average: bool = False
    initial_sale_at: AwareDatetime | None = None
    initial_sale_stars: StrictInt = Field(ge=0, le=2**63 - 1)
    initial_sale_price_minor: StrictInt = Field(ge=0, le=2**63 - 1)
    floor_price_minor: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)
    average_price_minor: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)
    listed_count: StrictInt | None = Field(default=None, ge=0, le=2**31 - 1)
    fragment_listed_count: StrictInt | None = Field(default=None, ge=0, le=2**31 - 1)
    fragment_listed_url: str | None = Field(default=None, max_length=512)
    last_sale: ProviderReportedLastSale | None = None

    @model_validator(mode="after")
    def valid_provider_clocks(self):
        if self.currency in {"TON", "XTR"}:
            raise ValueError("provider_currency_must_be_fiat")
        if self.observed_at > utcnow():
            raise ValueError("future_observation")
        if self.initial_sale_at and self.initial_sale_at > self.observed_at:
            raise ValueError("future_initial_sale")
        if self.last_sale:
            if self.last_sale.occurred_at > self.observed_at:
                raise ValueError("future_reported_sale")
            if self.initial_sale_at and self.last_sale.occurred_at < self.initial_sale_at:
                raise ValueError("contradictory_reported_sale")
        return self


class VerifiedValueTarget(Canonical):
    gift_id: UUID
    telegram_slug: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$", max_length=256)
    telegram_gift_id: str
    collection_id: str | None = None
    number: int | None = None


class OwnerGiftObservation(Canonical):
    """Public gift state with private owner identifiers replaced by a stable HMAC."""

    gift_id: UUID
    telegram_slug: str
    telegram_gift_id: str
    collection_id: str
    number: StrictInt = Field(gt=0)
    observed_at: AwareDatetime
    owner_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    owner_fingerprint_scope: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    attributes: tuple[Attribute, ...] = ()
    native_asks: tuple[dict[str, str], ...] = ()
    offers_possible: bool | None = None
    burned: bool = False
