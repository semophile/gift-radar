"""Read-only enrichment scheduling and strict native offer-query context."""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.domain import utcnow
from app.getgems_flow import service

A, B, C = ("EQ" + c * 46 for c in ("A", "B", "C"))
COLLECTION, PRIORITY, OTHER = ("EQ" + c * 46 for c in ("c", "p", "q"))


def listing(asset=A, collection=COLLECTION, *, offchain=False, price="1000000000", currency="TON"):
    return {
        "address": asset,
        "collectionAddress": collection,
        "kind": "OffchainNft" if offchain else "CollectionItem",
        "sale": {"type": "FixPriceSale", "currency": currency, "fullPrice": price},
    }


def offer(asset=A, collection=COLLECTION, *, collection_offer=False):
    return {
        "offerAddress": "EQ" + "o" * 46,
        "collectionAddress": collection,
        "nftAddress": asset,
        "isCollectionOffer": collection_offer,
        "currency": "TON",
        "fullPrice": "1000000000",
        "profitPrice": "980000000",
        "feePrice": "20000000",
        "royaltyPrice": "0",
        "isOffchain": False,
    }


async def run(
    monkeypatch,
    *,
    onchain=(),
    offchain=(),
    nft_offers=(),
    collection_offers=(),
    calibration=None,
    state_extra=None,
):
    at = utcnow()
    stored, calls, checkpoints, rates = [], [], [], []
    state = {"registry_epoch": at.timestamp(), **(state_extra or {})}
    cfg = SimpleNamespace(
        getgems_liquidity_enabled=False,
        getgems_liquidity_shadow_enabled=True,
        analytics_stale_seconds=300,
        getgems_liquidity_policy={"unchanged": True},
        telegram_value_rpc_per_hour=400,
        getgems_enabled=True,
    )
    before = deepcopy(vars(cfg))

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, *args):
            pass

        async def get(self, _model, identity):
            if identity[1] == "liquidity_enrichment":
                return SimpleNamespace(state=deepcopy(state))
            if identity[1] == "calibration":
                return calibration(at) if calibration else None
            return None

    class Sessions:
        def __call__(self):
            return Session()

        def begin(self):
            return Session()

    class Client:
        async def read(self, path, **kwargs):
            calls.append((path, kwargs))
            if "/nfts/offchain/on-sale/" in path:
                items = offchain
            elif "/nfts/on-sale/" in path:
                items = onchain
            elif "/offers/nft/" in path:
                items = nft_offers
            elif "/offers/collection/" in path:
                items = collection_offers
            else:
                raise AssertionError("unexpected read route")
            return {
                "status": "OK",
                "authorization": "never-persist-source-auth",
                "payload": {"success": True, "response": {"items": list(items), "cursor": None}},
            }

    async def read(_session, kind, *args, **kwargs):
        assert kind in ("history_sold", "nft_metadata")
        return [SimpleNamespace(source_asset_id=A, source_collection_id=COLLECTION)], False

    async def store(_sessions, facts):
        stored.extend(deepcopy(facts))
        return len(facts)

    async def save(_session, *args):
        checkpoints.append(deepcopy(args))

    async def rate(*args):
        rates.append(True)

    monkeypatch.setattr(service, "utcnow", lambda: at)
    monkeypatch.setattr(service, "read_rows", read)
    monkeypatch.setattr(service, "store", store)
    monkeypatch.setattr(service, "save_market_checkpoint", save)
    monkeypatch.setattr(service, "save_rate_state", rate)
    result = await service.enrich(SimpleNamespace(client=Client()), Sessions(), cfg)
    assert vars(cfg) == before
    assert rates == [True]
    assert "never-persist-source-auth" not in str((result, stored, checkpoints))
    return at, result, stored, calls


@pytest.mark.asyncio
async def test_empty_onchain_offer_query_records_observation_not_sale(monkeypatch):
    at, result, stored, calls = await run(monkeypatch, onchain=[listing()])
    assert [path for path, _ in calls if "/offers/nft/" in path] == ["/v1/offers/nft/" + A]
    nft = next(
        f for f in stored if f["kind"] == "offer_query" and f["payload"]["data"]["scope"] == "nft"
    )
    collection = next(
        f
        for f in stored
        if f["kind"] == "offer_query" and f["payload"]["data"]["scope"] == "collection"
    )
    for fact in (nft, collection):
        assert fact["payload"]["data"]["items_returned"] == 0
        assert fact["payload"]["data"]["active_count"] is None
        assert fact["payload"]["data"]["provider_cursor_exhausted"] is True
        assert fact["observed_at"] == at
        assert at <= fact["ingested_at"] <= utcnow()
        assert fact["source_collection_id"] == COLLECTION
        assert fact["payload"]["execution_confirmed"] is False
    assert nft["source_asset_id"] == A
    assert all(not f["kind"].startswith("history_") for f in stored)
    assert result["nft_offer_last_status"] == "OK"


@pytest.mark.asyncio
async def test_offchain_listing_does_not_call_onchain_nft_offer_endpoint(monkeypatch):
    _, _, stored, calls = await run(monkeypatch, offchain=[listing(offchain=True)])
    assert not any("/offers/nft/" in path for path, _ in calls)
    assert not any(
        f["kind"] == "offer_query" and f["payload"]["data"]["scope"] == "nft" for f in stored
    )


@pytest.mark.asyncio
async def test_only_verified_ton_fixed_ask_can_rank_for_bounded_nft_probe(monkeypatch):
    valid = listing(A, price="1000000000")
    usd = listing(B, price="1", currency="USDT")
    malformed = listing(C, price="not-a-nano")
    _, _, _, calls = await run(monkeypatch, onchain=[usd, malformed, valid])
    assert [path for path, _ in calls if "/offers/nft/" in path] == ["/v1/offers/nft/" + A]


@pytest.mark.asyncio
@pytest.mark.parametrize("future", [False, True])
async def test_empirical_priority_only_known_calibration_and_only_missing_offer_input(
    monkeypatch, future
):
    def calibration(at):
        return SimpleNamespace(
            observed_at=at + timedelta(seconds=1) if future else at - timedelta(seconds=1),
            state={
                "observations_cutoff": (at - timedelta(seconds=2)).isoformat(),
                "collections": {
                    PRIORITY: {
                        "reasons": ["ACTIVE_OFFER_CONTEXT_UNKNOWN"],
                        "observed_provider_sold": 3,
                    },
                    OTHER: {
                        "reasons": ["ACTIVE_OFFER_CONTEXT_UNKNOWN", "OTHER_UNKNOWN"],
                        "observed_provider_sold": 10000,
                    },
                },
            },
        )

    at, state, stored, calls = await run(monkeypatch, calibration=calibration)
    expected = COLLECTION if future else PRIORITY
    assert calls[0][0] == "/v1/nfts/on-sale/" + expected
    assert state["collection_context_polled"] == {expected: at.timestamp()}
    fact = next(f for f in stored if f["kind"] == "offer_query")
    assert fact["source_collection_id"] == expected
    assert fact["observed_at"] == at
    assert fact["payload"]["data"]["scope"] == "collection"


@pytest.mark.asyncio
async def test_recent_collection_poll_is_not_reprioritized(monkeypatch):
    now = utcnow()

    def calibration(at):
        return SimpleNamespace(
            observed_at=at - timedelta(seconds=1),
            state={
                "collections": {
                    PRIORITY: {
                        "reasons": ["ACTIVE_OFFER_CONTEXT_UNKNOWN"],
                        "observed_provider_sold": 100,
                    },
                }
            },
        )

    _, state, _, calls = await run(
        monkeypatch,
        calibration=calibration,
        state_extra={"collection_context_polled": {PRIORITY: now.timestamp()}},
    )
    assert calls[0][0] == "/v1/nfts/on-sale/" + COLLECTION
    assert PRIORITY in state["collection_context_polled"]


@pytest.mark.asyncio
async def test_unexpected_offer_native_identity_is_never_stored_as_safe_offer(monkeypatch):
    wrong_nft = offer(asset=B)
    wrong_collection = offer(asset=A, collection=OTHER)
    _, _, stored, _ = await run(
        monkeypatch,
        onchain=[listing()],
        nft_offers=[wrong_nft, wrong_collection],
        collection_offers=[wrong_collection],
    )
    assert not [f for f in stored if f["kind"] == "offer_quote"]


@pytest.mark.asyncio
async def test_null_sale_does_not_crash_other_valid_fixed_listing(monkeypatch):
    malformed = listing(B)
    malformed["sale"] = None
    _, _, _, calls = await run(monkeypatch, onchain=[malformed, listing()])
    assert [path for path, _ in calls if "/offers/nft/" in path] == ["/v1/offers/nft/" + A]


@pytest.mark.asyncio
async def test_contradictory_collection_scope_is_not_stored_and_valid_scope_is_fresh(monkeypatch):
    invalid = offer(asset=A, collection_offer=True)
    valid = offer(asset=None, collection_offer=True)
    valid["offerAddress"] = "EQ" + "v" * 46
    at, _, stored, _ = await run(
        monkeypatch, onchain=[listing()], collection_offers=[invalid, valid], nft_offers=[invalid]
    )
    saved = [f for f in stored if f["kind"] == "offer_quote"]
    assert len(saved) == 1
    assert saved[0]["payload"]["data"]["offerAddress"] == "EQ" + "v" * 46
    assert saved[0]["source_collection_id"] == COLLECTION
    assert saved[0]["source_asset_id"] is None
    assert saved[0]["observed_at"] == at
    assert saved[0]["payload"]["execution_confirmed"] is False
