from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import SecretStr

from app.adapters.base import SourceUnavailable, UnsupportedCapability
from app.adapters.getgems import GetgemsAdapter, page, safe_item
from app.config import MarketScope, Settings

ASSET = "EQ" + "a" * 46
COLLECTION = "EQ" + "b" * 46
OTHER = "EQ" + "c" * 46
AT = datetime(2026, 10, 13, tzinfo=UTC)
SCOPE = MarketScope(
    collection_id="1234",
    source_collection_id=COLLECTION,
    name="Fresh Socks",
    mapping_evidence="synthetic:verified-collection-address-and-official-slug",
    telegram_slug_prefix="FreshSocks",
)


def settings(**extra):
    return Settings(
        _env_file=None,
        getgems_enabled=True,
        getgems_api_key=SecretStr("synthetic-key"),
        getgems_collections=[SCOPE],
        **extra,
    )


def listing(**extra):
    result = {
        "address": ASSET,
        "collectionAddress": COLLECTION,
        "kind": "CollectionItem",
        "name": "Fresh Socks #96061",
        "index": 999,
        "ownerAddress": OTHER,
        "actualOwnerAddress": OTHER,
        "attributes": [
            {"traitType": "Model", "value": "Courage", "rarityPercent": "3"},
            {"traitType": "Backdrop", "value": "Carrot Juice", "rarityPercent": "1.5"},
            {"traitType": "Symbol", "value": "Basketball", "rarityPercent": "0.4"},
        ],
        "sale": {
            "type": "FixPriceSale",
            "fullPrice": "4700000001",
            "currency": "TON",
            "version": "opaque,s:telemint:TON,m:sample",
            "contractType": "telemint",
            "contractAddress": None,
            "marketplaceFee": "235000000",
            "royaltyAmount": "0",
            "marketplaceFeeAddress": OTHER,
            "royaltyAddress": OTHER,
        },
    }
    result.update(extra)
    return result


def envelope(rows, cursor=None):
    return {"success": True, "response": {"items": rows, "cursor": cursor}}


async def test_exact_native_nano_price_and_verified_slug_identity():
    adapter = GetgemsAdapter(settings())
    row = listing()
    result = adapter.normalize(row, SCOPE, AT)
    assert result.price == result.raw_price == result.price_ton == Decimal("4.700000001")
    assert result.identity.number == 96061
    assert result.identity.telegram_slug == "FreshSocks-96061"
    assert result.identity.gift_id is None
    assert result.identity.source_gift_id == result.source_listing_id == ASSET
    assert result.identity.collection_verified
    assert result.listed_at is None and result.seller is None
    assert [item.rarity_permille for item in result.attributes] == [30, 15, 4]
    assert result.provenance["raw_full_price_nano"] == "4700000001"
    assert result.provenance["sale_version"] == row["sale"]["version"]
    assert result.provenance["fees"] == "unknown"
    assert OTHER not in str(result.model_dump())
    await adapter.close()


async def test_rarity_never_rounds_unrepresentable_percent():
    adapter = GetgemsAdapter(settings())
    row = listing()
    row["attributes"][0]["rarityPercent"] = "3.69"
    result = adapter.normalize(row, SCOPE, AT)
    assert result.attributes[0].rarity_permille is None
    assert safe_item(row)["attributes"][0]["rarityPercent"] == "3.69"
    row["attributes"][0]["rarityPercent"] = "0.999999999999999999999999999999999999999999"
    assert adapter.normalize(row, SCOPE, AT).attributes[0].rarity_permille is None
    await adapter.close()


@pytest.mark.parametrize(
    "overrides",
    [
        {"collectionAddress": OTHER},
        {"address": "96061"},
        {"kind": "SyntheticItem"},
        {"kind": "OffchainSticker"},
        {"name": "Fresh Socks #096061"},
        {"name": "FreshSocks #96061"},
        {"name": "Fresh Socks #96061 extra"},
        {"name": None},
        {"name": "Fresh Socks #2147483648"},
        {"telegramSlug": "FreshSocks-1"},
        {"nftAddress": OTHER},
        {"warning": {"type": "NftBanFromFragment", "reason": "private-reason"}},
        {"warning": {}},
        {"currency": "USDT"},
    ],
)
async def test_identity_scope_kind_and_warning_rejections(overrides):
    adapter = GetgemsAdapter(settings())
    with pytest.raises(ValueError, match="getgems_|Collectible"):
        adapter.normalize(listing(**overrides), SCOPE, AT)
    await adapter.close()


@pytest.mark.parametrize(
    "sale_change",
    [
        {"type": "Auction"},
        {"currency": "USDT"},
        {"fullPrice": 4.7},
        {"fullPrice": "4.7"},
        {"fullPrice": "0"},
        {"fullPrice": "-1"},
        {"fullPrice": True},
        {"fullPrice": "NaN"},
        {"fullPrice": "1e9"},
        {"fullPrice": "0x123"},
        {"version": None},
        {"version": "user_auth=secret"},
        {"contractType": "unknown"},
    ],
)
async def test_auction_token_zero_and_approximate_prices_not_promoted(sale_change):
    adapter = GetgemsAdapter(settings())
    row = listing()
    row["sale"].update(sale_change)
    with pytest.raises(ValueError, match="getgems_"):
        adapter.normalize(row, SCOPE, AT)
    await adapter.close()


async def test_attribute_conflict_and_bad_rarity_rejected():
    adapter = GetgemsAdapter(settings())
    row = listing()
    row["attributes"].append({"traitType": "Model", "value": "Hermes"})
    with pytest.raises(ValueError, match="attribute_conflict"):
        adapter.normalize(row, SCOPE, AT)
    row = listing()
    row["attributes"][0]["rarityPercent"] = "NaN"
    with pytest.raises(ValueError, match="rarity_invalid"):
        adapter.normalize(row, SCOPE, AT)
    await adapter.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"success": False, "response": {"items": [], "cursor": None}},
        {"success": 1, "response": {"items": [], "cursor": None}},
        {"success": True, "response": None},
        {"success": True, "response": {"items": []}},
        envelope([1]),
        envelope([], 1),
        envelope([], "x" * 1025),
        envelope([{}] * 101),
    ],
    ids=[
        "failed",
        "nonboolean",
        "null",
        "missing-cursor",
        "nondict-item",
        "bad-cursor",
        "long-cursor",
        "oversized-page",
    ],
)
def test_provider_page_contract_rejected(payload):
    with pytest.raises(ValueError, match="getgems_provider_"):
        page(payload)


def test_page_preserves_raw_rows_until_caller_sanitizes():
    row = listing()
    rows, cursor = page(envelope([row], "opaque-cursor"))
    assert rows[0] is row
    assert cursor == "opaque-cursor"
    assert "ownerAddress" in rows[0]


def test_sanitized_listing_history_and_offer_exclude_personal_and_secret_fields():
    row = listing(
        description="private-description",
        image="https://private.example",
        imageSizes={"96": "https://private.example"},
        user_auth="synthetic-token",
        cookies={"session": "synthetic-token"},
        Authorization="synthetic-token",
        typeData={
            "type": "sold",
            "price": "4.7",
            "priceNano": "4700000000",
            "currency": "TON",
            "rejectFromGlobalTop": False,
            "oldOwner": OTHER,
            "newOwner": OTHER,
            "owner": OTHER,
            "signature": "synthetic-token",
        },
        time="2026-10-13T00:00:00Z",
        timestamp=1791849600000,
        lt="1234567",
        hash="abc123",
        isOffchain=True,
        offerAddress=ASSET,
        nftAddress=ASSET,
        fullPrice="4800000000",
        profitPrice="4700000000",
        feePrice="100000000",
        royaltyPrice="0",
        feeAddress=OTHER,
        royaltyAddress=OTHER,
        finishAt=1791949600,
        isCollectionOffer=False,
        maxQuantity=2,
        purchasedQuantity=1,
    )
    row["sale"]["owner"] = OTHER
    result = safe_item(row)
    text = str(result)
    assert OTHER not in text
    assert "synthetic-token" not in text
    assert "private-description" not in text
    assert "https://" not in text
    assert result["address"] == ASSET and result["collectionAddress"] == COLLECTION
    assert result["sale"]["fullPrice"] == "4700000001"
    assert result["typeData"] == {
        "type": "sold",
        "price": "4.7",
        "priceNano": "4700000000",
        "currency": "TON",
        "rejectFromGlobalTop": False,
    }
    assert result["offerAddress"] == ASSET and result["profitPrice"] == "4700000000"
    assert result["finishAt"] == 1791949600
    assert "marketplaceFeeAddress" not in result["sale"]
    assert safe_item({"sale": {"sale": {"user_auth": "synthetic-token"}}}) == {"sale": {}}
    assert safe_item({"name": "https://private.example?user_auth=secret"}) == {}
    assert safe_item({"maxQuantity": 10**1000, "purchasedQuantity": float("nan")}) == {}


async def test_disabled_without_feature_key_scope_or_slug():
    for changes in (
        {"getgems_enabled": False},
        {"getgems_api_key": None},
        {"getgems_collections": []},
        {"getgems_collections": [SCOPE.model_copy(update={"telegram_slug_prefix": None})]},
        {"getgems_collections": [SCOPE.model_copy(update={"source_collection_id": "serial"})]},
    ):
        config = settings().model_copy(update=changes)
        adapter = GetgemsAdapter(config)
        assert await adapter.healthcheck() == "disabled"
        with pytest.raises(SourceUnavailable, match="getgems_disabled"):
            await adapter.get_listings(SCOPE.collection_id)
        await adapter.close()


async def test_capabilities_never_offer_write_or_infer_sales():
    adapter = GetgemsAdapter(settings())
    assert adapter.capabilities.supports_sales_history
    assert adapter.capabilities.supports_offers
    assert not adapter.capabilities.supports_buy
    assert not adapter.capabilities.supports_listing
    with pytest.raises(UnsupportedCapability):
        await adapter.get_recent_sales()
    await adapter.close()


async def test_both_read_routes_deduplicate_and_keep_partial(monkeypatch):
    adapter = GetgemsAdapter(settings())
    calls = []

    async def read(path, **query):
        calls.append((path, query))
        row = listing()
        if "/offchain/" in path:
            row["kind"] = "OffchainNft"
            row["sale"]["contractType"] = "offchain"
            row["sale"]["version"] = "new-version"
        return {"status": "OK", "payload": envelope([row])}

    monkeypatch.setattr(adapter.client, "read", read)
    result = await adapter.get_listings(SCOPE.collection_id)
    assert len(calls) == 2
    assert all(query["limit"] == 100 for _, query in calls)
    assert all(path.endswith(COLLECTION) for path, _ in calls)
    assert len(result.listings) == 1
    assert result.listings[0].source_listing_id == ASSET
    assert result.listings[0].provenance["sale_version"] == "new-version"
    assert result.quality["duplicates"] == 1
    assert result.quality["pages"] == 2
    assert result.complete is False
    await adapter.close()


async def test_cursor_loop_and_scope_rejection_are_visible(monkeypatch):
    adapter = GetgemsAdapter(settings(getgems_pages_per_scope=3))
    calls = []

    async def read(path, **query):
        calls.append((path, query))
        if "/offchain/" in path:
            return {"status": "OK", "payload": envelope([listing(collectionAddress=OTHER)])}
        return {"status": "OK", "payload": envelope([listing()], "same-cursor")}

    monkeypatch.setattr(adapter.client, "read", read)
    result = await adapter.get_listings(SCOPE.collection_id)
    assert len(calls) == 3
    assert calls[1][1]["after"] == "same-cursor"
    assert result.quality["onchain_error_code"] == "cursor_loop"
    assert result.quality["rejected"] == 1
    assert result.quality["error_code"] == "cursor_loop"
    assert not result.complete
    await adapter.close()


async def test_failed_route_preserves_other_route_and_no_secret_error(monkeypatch):
    adapter = GetgemsAdapter(settings())

    async def read(path, **query):
        if "/offchain/" not in path:
            raise RuntimeError("request-body-owner-secret-api-key")
        return {"status": "OK", "payload": envelope([listing(kind="OffchainNft")])}

    monkeypatch.setattr(adapter.client, "read", read)
    result = await adapter.get_listings(SCOPE.collection_id)
    assert len(result.listings) == 1
    assert result.quality["errors"] == 1
    assert "request-body-owner-secret-api-key" not in str(result.model_dump())
    assert not result.complete
    await adapter.close()


async def test_429_does_not_attempt_second_route(monkeypatch):
    adapter = GetgemsAdapter(settings())
    calls = []

    async def read(path, **query):
        calls.append(path)
        return {"status": "RATE_LIMITED", "payload": None}

    monkeypatch.setattr(adapter.client, "read", read)
    with pytest.raises(SourceUnavailable, match="getgems_read_unavailable"):
        await adapter.get_listings(SCOPE.collection_id)
    assert len(calls) == 1
    assert adapter.last_quality["onchain_error_code"] == "getgems_rate_limited"
    await adapter.close()


async def test_one_asset_cannot_change_canonical_identity_within_scan(monkeypatch):
    adapter = GetgemsAdapter(settings())

    async def read(path, **query):
        row = listing()
        if "/offchain/" in path:
            row = deepcopy(row)
            row["name"] = "Fresh Socks #1"
        return {"status": "OK", "payload": envelope([row])}

    monkeypatch.setattr(adapter.client, "read", read)
    result = await adapter.get_listings(SCOPE.collection_id)
    assert result.listings[0].identity.number == 96061
    assert result.quality["rejected"] == 1
    assert result.quality["error_code"] == "identity_conflict"
    await adapter.close()


async def test_page_cap_never_claims_exhaustive_market(monkeypatch):
    adapter = GetgemsAdapter(settings(getgems_pages_per_scope=2))
    calls = []

    async def read(path, **query):
        calls.append((path, query))
        if "/offchain/" in path:
            return {"status": "OK", "payload": envelope([])}
        return {
            "status": "OK",
            "payload": envelope([listing()], f"cursor-{len(calls)}"),
        }

    monkeypatch.setattr(adapter.client, "read", read)
    result = await adapter.get_listings(SCOPE.collection_id)
    assert len(calls) == 3
    assert result.quality["onchain_error_code"] == "page_cap"
    assert result.quality["error_code"] == "page_cap"
    assert result.quality["complete"] == 0
    assert result.complete is False
    await adapter.close()


async def test_collector_cancellation_propagates(monkeypatch):
    import asyncio

    adapter = GetgemsAdapter(settings())

    async def read(path, **query):
        raise asyncio.CancelledError

    monkeypatch.setattr(adapter.client, "read", read)
    with pytest.raises(asyncio.CancelledError):
        await adapter.get_listings(SCOPE.collection_id)
    await adapter.close()
