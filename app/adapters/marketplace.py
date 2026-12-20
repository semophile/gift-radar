"""Shared normalization helpers for experimental marketplace read contracts."""

import hashlib
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext

from pydantic import AwareDatetime, TypeAdapter

from app.adapters.base import MarketAdapter, SourceUnavailable
from app.adapters.http import ReadOnlyHTTP
from app.config import MarketScope, Settings
from app.domain import Attribute, Collection, GiftIdentity


def identifier(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("Invalid source identifier")
    result = str(value)
    if not result or len(result) > 128:
        raise ValueError("Invalid source identifier")
    return result


def number(value) -> int:
    result = identifier(value)
    if not re.fullmatch(r"[1-9][0-9]*", result):
        raise ValueError("Invalid collectible number")
    serial = int(result)
    if serial > 2_147_483_647:
        raise ValueError("Collectible number exceeds database range")
    return serial


def amount(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Price must use exact decimal input")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise ValueError("Invalid amount") from None
    if not result.is_finite() or result < 0 or result >= Decimal(10) ** 29:
        raise ValueError("Invalid amount")
    with localcontext() as ctx:
        ctx.prec = 50
        if result != result.quantize(Decimal("0.000000001")):
            raise ValueError("Amount exceeds database precision")
    return result


def timestamp(value) -> datetime | None:
    if value is None:
        return None
    return TypeAdapter(AwareDatetime).validate_python(value)


def integral_rarity(value) -> int | None:
    if value is None:
        return None
    probability = amount(value)
    if probability > 1000:
        raise ValueError("Invalid rarity per mille")
    return int(probability) if probability == int(probability) else None


def label_attribute(kind, label: str, rarity=None) -> Attribute:
    if not isinstance(label, str) or not label or len(label) > 256:
        raise ValueError("Invalid attribute label")
    # This is an explicitly namespaced label fingerprint, NOT a Telegram document ID.
    key = hashlib.sha256(f"{kind}:{label}".encode()).hexdigest()
    if rarity is not None:
        probability = amount(rarity)
        if probability != int(probability) or probability > 1000:
            raise ValueError("Invalid rarity per mille")
        rarity = int(probability)
    return Attribute(kind=kind, source_id=f"label:{key}", name=label, rarity_permille=rarity)


class ConfiguredMarket(MarketAdapter):
    http: ReadOnlyHTTP

    def __init__(self, settings: Settings):
        self.settings = settings
        self.scopes = {scope.collection_id: scope for scope in settings.market_scopes(self.source)}

    @property
    def cooldown_remaining_seconds(self) -> float:
        return self.http.cooldown_remaining_seconds

    def scope(self, collection_id: str) -> MarketScope:
        try:
            return self.scopes[collection_id]
        except KeyError:
            raise SourceUnavailable("Unconfigured collection scope") from None

    async def get_collections(self) -> list[Collection]:
        # Deliberately only operator-verified mappings. A remote catalog is not a canonical map.
        return [
            Collection(id=scope.collection_id, name=scope.name) for scope in self.scopes.values()
        ]

    def identity(self, scope: MarketScope, source_id, serial) -> GiftIdentity:
        return GiftIdentity(
            source=self.source,
            source_gift_id=identifier(source_id),
            collection_id=scope.collection_id,
            collection=scope.name,
            number=number(serial),
            collection_verified=True,
        )

    def provenance(self, scope: MarketScope, endpoint: str, contract: str) -> dict[str, str]:
        return {
            "endpoint": endpoint,
            "contract": contract,
            "source_collection_id": scope.source_collection_id,
            "mapping_evidence": scope.mapping_evidence,
            "identity_basis": "operator_verified_collection_number",
            "price_basis": "provider_listing_quote",
            "fees": "unknown",
        }
