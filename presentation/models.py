"""Public DTO projection. No raw payloads or actor identities cross this boundary."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from app.adapters.listing_links import exact_url


class CandidateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    asset_address: str
    collection_address: str
    collection_name: str | None = None
    gift_name: str | None = None
    gift_number: int | None = None
    image_url: str | None = None
    observed_at: datetime
    noticed_at: datetime
    ask_ton: str | None = None
    reference_ton: str | None = None
    discount_pct: str | None = None
    model: str | None = None
    backdrop: str | None = None
    liquidity_regime: str | None = None
    sold_1h: int | None = None
    sold_6h: int | None = None
    sold_24h: int | None = None
    best_offer_ton: str | None = None
    evidence_tier: str | None = None
    signal_type: str
    signal_reason: str | None = None
    policy_version: str
    status: str = "UNKNOWN"
    provider_sold_at: datetime | None = None
    provider_sold_price_ton: str | None = None
    time_to_provider_sale_seconds: float | None = None
    repriced_at: datetime | None = None
    repriced_to_ton: str | None = None
    cancelled_at: datetime | None = None
    getgems_url: str | None = None
    research_only: bool
    paper_only: bool = True
    evidence_as_of: datetime
    timeline: list[dict[str, str | None]] = []


def decimal_text(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        return str(number) if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def stored_url(value, asset, collection):
    url = exact_url(value, "getgems", asset)
    if not url:
        return None
    # Require BOTH native identities, never construct a route or map by display name.
    parts = urlsplit(url).path.split("/")
    return url if collection in parts else None


def image_reference(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    u = urlsplit(value)
    # Public persisted NFT media only. No local/private URLs or query-string credentials.
    allowed = (
        "getgems.io",
        "getgems.org",
        "fragment.com",
        "nft.fragment.com",
        "nfts.fragment.com",
        "cdn.getgems.io",
        "s.getgems.io",
    )
    if u.scheme != "https" or u.hostname not in allowed or u.query or u.fragment:
        return None
    return value if not u.username and not u.password else None
