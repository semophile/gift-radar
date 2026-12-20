from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.domain import Collection, ListingBatch

if TYPE_CHECKING:
    from app.config import Settings


@dataclass(frozen=True)
class Capabilities:
    supports_sales_history: bool = False
    supports_offers: bool = False
    supports_buy: bool = False
    supports_listing: bool = False
    supports_attribute_filters: bool = False


class UnsupportedCapability(NotImplementedError):
    pass


class SourceUnavailable(Exception):
    parse_stage: str | None = None
    error_category: str | None = None


class MarketAdapter(ABC):
    source: str
    settings: "Settings"
    capabilities = Capabilities()

    @property
    def cooldown_remaining_seconds(self) -> float:
        return 0.0

    @abstractmethod
    async def get_collections(self) -> list[Collection]: ...

    @abstractmethod
    async def get_listings(self, collection_id: str) -> ListingBatch: ...

    @abstractmethod
    async def healthcheck(self) -> str: ...

    async def get_recent_sales(self):
        raise UnsupportedCapability("No verified sales feed")

    async def get_offers(self):
        raise UnsupportedCapability("No verified offers feed")

    async def get_floor(self, collection_id: str):
        raise UnsupportedCapability("Use persisted, currency-separated snapshots")

    async def get_gift(self, slug: str):
        raise UnsupportedCapability("Gift lookup unavailable")

    async def close(self) -> None:
        return None
