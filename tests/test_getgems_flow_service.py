"""Service conversion contracts; no network or production writes."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest

from app.domain import utcnow
from app.getgems_flow.metrics import Decision
from app.getgems_flow.service import (
    attributes,
    candidate,
    clean,
    controls,
    cycle,
    enrich,
    event,
    offers,
    run_worker,
)

ASSET = "EQ" + "a" * 46
COLLECTION = "EQ" + "b" * 46


def test_offer_expiry_currency_restrictions_and_corrections():
    at = utcnow()
    a = row(at - timedelta(seconds=30))
    a.payload = {
        "data": {
            "offerAddress": "offer1",
            "currency": "TON",
            "fullPrice": "1000000000",
            "profitPrice": "980000000",
            "feePrice": "20000000",
            "royaltyPrice": "0",
            "collectionAddress": COLLECTION,
            "finishAt": int(at.timestamp() * 1000) + 1000,
            "isCollectionOffer": True,
            "maxQuantity": 1,
            "purchasedQuantity": 0,
        }
    }
    assert offers([a], COLLECTION, "TON", at, 300)["best_unrestricted_collection_offer"] == "1"
    a.payload["data"]["attributes"] = [{"traitType": "Model", "value": "M"}]
    assert offers([a], COLLECTION, "TON", at, 300)["best_unrestricted_collection_offer"] is None
    a.payload["data"]["finishAt"] = int(at.timestamp() * 1000)
    assert offers([a], COLLECTION, "TON", at, 300)["count_observed_active"] == 0
    assert offers([a], COLLECTION, "USDT", at, 300)["count_observed_active"] == 0


def row(at=None):
    at = at or utcnow()
    return SimpleNamespace(
        id=uuid4(),
        record_key="synthetic",
        source_asset_id=ASSET,
        source_collection_id=COLLECTION,
        observed_at=at,
        ingested_at=at,
        event_at=at,
        kind="history_sold",
        payload={
            "data": {
                "address": ASSET,
                "collectionAddress": COLLECTION,
                "typeData": {"currency": "TON", "priceNano": "10000000000"},
                "sale": {"type": "FixPriceSale", "currency": "TON", "fullPrice": "10000000000"},
                "attributes": [
                    {"traitType": "Model", "value": "M"},
                    {"traitType": "Backdrop", "value": "B"},
                ],
            }
        },
    )


def test_event_uses_native_identity_prices_and_exact_metadata():
    r = row()
    e = event(r, {ASSET: r}, r.ingested_at)
    assert e.asset == ASSET and e.collection == COLLECTION and e.price == Decimal(10)
    assert dict(e.attributes) == {"model": "M", "backdrop": "B"}
    r.source_collection_id = "wrong"
    assert attributes(r, ASSET, COLLECTION, r.ingested_at) == {}


def test_candidate_fixed_price_and_future_metadata_not_leaked():
    r = row()
    r.payload["data"]["attributes"] = []
    meta = row(r.observed_at + timedelta(seconds=1))
    c, reason = candidate(r, meta, r.observed_at, 300)
    assert reason is None and c.ask == 10 and c.model is None
    r.payload["data"]["sale"]["type"] = "Auction"
    assert candidate(r, None, r.observed_at, 300)[1] == "FIXED_PRICE_REQUIRED"


@pytest.mark.parametrize("kind", ["history_sold", "history_cancelSale"])
def test_later_lifecycle_closes_old_ask(kind):
    r = row()
    later = row(r.observed_at + timedelta(seconds=1))
    later.kind = kind
    assert candidate(r, None, later.observed_at, 300, [later])[1] == "LATER_PROVIDER_LIFECYCLE"
    later.ingested_at += timedelta(hours=1)
    assert candidate(r, None, later.observed_at, 300, [later])[1] is None


def test_candidate_identity_conflict_stale_and_controls():
    r = row()
    at = r.observed_at
    c, _ = candidate(r, r, at, 300)
    assert candidate(r, r, at + timedelta(seconds=301), 300)[1] == "STALE_QUOTE"
    assert len(controls(c, [c, replace(c, asset="other")], at)) == 1
    assert controls(c, [replace(c, asset="other", collection="wrong")], at) == []
    assert controls(c, [replace(c, asset="other", ingested_at=at + timedelta(seconds=1))], at) == []
    meta = row(at)
    meta.payload["data"]["address"] = "wrong"
    assert candidate(r, meta, at, 300)[1] == "METADATA_IDENTITY_CONFLICT"


def test_dataclass_clean_is_structured_not_repr():
    at = utcnow()
    result = Decision(
        "v",
        at,
        COLLECTION,
        ASSET,
        "SKIP",
        ("UNKNOWN",),
        (),
        (),
        Decimal(12),
        Decimal("0.2"),
        "calibration",
    )
    encoded = clean(result)
    assert encoded["decision"] == "SKIP" and encoded["reference"] == "12"
    assert encoded["reasons"] == ["UNKNOWN"]


@pytest.mark.asyncio
async def test_disabled_hooks_do_not_access_database_or_network():
    cfg = SimpleNamespace(getgems_liquidity_enabled=False)
    assert (await cycle(None, cfg))["status"] == "DISABLED"
    assert (await enrich(None, None, cfg))["status"] == "DISABLED"
    assert await run_worker(None, None, cfg) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("decision,expected", [("SKIP", "SKIP"), ("LIQUID_WATCH", "WATCH")])
async def test_cycle_structured_decision_and_controls_only_for_qualified(
    monkeypatch, decision, expected
):
    from app.getgems_flow import service

    at = utcnow()
    quote = row(at)
    artifacts = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, *args):
            pass

        async def get(self, *args):
            return None

    async def read(_session, kind, *args, **kwargs):
        return ([quote] if kind in ("listing_quote", "nft_metadata") else []), False

    async def append(_session, **kwargs):
        artifacts.append(kwargs)

    async def save(*args):
        pass

    monkeypatch.setattr(service, "utcnow", lambda: at)
    monkeypatch.setattr(service, "read_rows", read)
    monkeypatch.setattr(service, "append_artifact", append)
    monkeypatch.setattr(service, "save_market_checkpoint", save)
    monkeypatch.setattr(
        service,
        "decide",
        lambda *a, **kwargs: Decision(
            "v",
            at,
            COLLECTION,
            ASSET,
            decision,
            ("UNKNOWN",) if decision == "SKIP" else (),
            (),
            (),
            Decimal(12),
            Decimal("0.2"),
            "synthetic-explicit-policy",
        ),
    )
    cfg = SimpleNamespace(
        getgems_liquidity_enabled=True,
        analytics_stale_seconds=300,
        analytics_min_comparables=2,
        getgems_liquidity_policy={
            "calibration_id": "synthetic-explicit-policy",
            "minimum_hourly_sales": 2,
            "minimum_comparables": 2,
            "minimum_discount": "0.1",
            "stale_seconds": 300,
        },
    )
    status = await cycle(SimpleNamespace(begin=Session), cfg)
    payload = next(a["payload"] for a in artifacts if a["kind"] == "decision")
    assert payload["opportunity"]["decision"] == expected
    assert payload["evaluation"]["decision"] == decision
    assert payload["reasons"] == (["UNKNOWN"] if decision == "SKIP" else ["CONTROL_UNAVAILABLE"])
    assert status["watch"] == (1 if expected == "WATCH" else 0)
    if expected == "WATCH":
        assert payload["control_status"] == "UNAVAILABLE"
        assert payload["controls"] == []
        assert payload["liquidity_decision"] == "LIQUID_WATCH"
        # New semantics need a distinct append-only identity from the old v2 gate.
        legacy_key = uuid5(
            NAMESPACE_URL,
            f"{service.VERSION}:getgems-context-controls-v2:decision:"
            f"{quote.id}:{int(at.timestamp()) // 300}",
        )
        assert payload["id"] != str(legacy_key)
        assert payload["decision_context_version"] != "getgems-context-controls-v2"


@pytest.mark.asyncio
async def test_cycle_freezes_causal_controls_excludes_all_qualified_and_passes_context(monkeypatch):
    from app.getgems_flow import service

    at = utcnow()
    artifacts, decide_context = [], {}
    quotes, metadata = [], []
    target = "EQ" + "A" * 46
    other_qualified = "EQ" + "z" * 46
    near, far, future = ("EQ" + c * 46 for c in ("B", "C", "Y"))
    # >20 candidates guarantees the other eligible WATCH is outside output rotation.
    for character in ["A", "B", "C", *"DEFGHIJKLMNOPQRSTUVWX", "Y", "z"]:
        asset = "EQ" + character * 46
        quote = row(at - timedelta(seconds=10))
        quote.source_asset_id = asset
        quote.payload["data"].update(
            address=asset, kind="OffchainNft", listing_url=f"https://getgems.io/item/{asset}"
        )
        quote.payload["data"]["sale"].update(
            fullPrice={near: "10100000000", far: "12000000000"}.get(asset, "10000000000"),
            marketplaceFee="200000000",
            royaltyAmount="0",
        )
        if asset not in (target, near, far, future, other_qualified):
            quote.payload["data"]["attributes"][0]["value"] = "DifferentModel"
        meta = row(quote.observed_at)
        meta.source_asset_id = asset
        meta.payload = deepcopy(quote.payload)
        if asset == future:
            meta.ingested_at = at + timedelta(seconds=1)
        quotes.append(quote)
        metadata.append(meta)
    offer = row(at - timedelta(seconds=5))
    offer.kind = "offer_quote"
    offer.source_asset_id = None
    offer.payload = {
        "data": {
            "collectionAddress": COLLECTION,
            "nftAddress": None,
            "offerAddress": "native-offer",
            "currency": "TON",
            "fullPrice": "9000000000",
            "profitPrice": "8820000000",
            "feePrice": "180000000",
            "royaltyPrice": "0",
            "isCollectionOffer": True,
            "isOffchain": True,
            "maxQuantity": 1,
            "purchasedQuantity": 0,
            "finishAt": int((at + timedelta(hours=1)).timestamp() * 1000),
        }
    }

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, *args):
            pass

        async def get(self, *args):
            return None

    async def read(_session, kind, *args, **kwargs):
        return {"listing_quote": quotes, "nft_metadata": metadata, "offer_quote": [offer]}.get(
            kind, []
        ), False

    async def append(_session, **kwargs):
        artifacts.append(kwargs)

    async def save(*args):
        pass

    def decide(item, *args, **kwargs):
        decide_context[item.asset] = kwargs
        qualified = item.asset in (target, other_qualified)
        return Decision(
            "v",
            at,
            COLLECTION,
            item.asset,
            "LIQUID_WATCH" if qualified else "SKIP",
            () if qualified else ("NOT_WATCH",),
            (),
            (),
            Decimal(12),
            Decimal("0.2"),
            "synthetic-explicit-policy",
        )

    monkeypatch.setattr(service, "utcnow", lambda: at)
    monkeypatch.setattr(service, "read_rows", read)
    monkeypatch.setattr(service, "append_artifact", append)
    monkeypatch.setattr(service, "save_market_checkpoint", save)
    monkeypatch.setattr(service, "decide", decide)
    cfg = SimpleNamespace(
        getgems_liquidity_enabled=True,
        analytics_stale_seconds=300,
        analytics_min_comparables=2,
        getgems_liquidity_policy={
            "calibration_id": "synthetic-explicit-policy",
            "minimum_hourly_sales": 2,
            "minimum_comparables": 2,
            "minimum_discount": "0.1",
            "stale_seconds": 300,
        },
    )
    status = await cycle(SimpleNamespace(begin=Session), cfg)
    decisions = [a["payload"] for a in artifacts if a["kind"] == "decision"]
    assert len(decisions) == 20
    assert other_qualified in decide_context
    assert other_qualified not in {p["source_asset_id"] for p in decisions}
    selected = next(p for p in decisions if p["source_asset_id"] == target)
    assert selected["opportunity"]["decision"] == "WATCH"
    assert selected["control_status"] == "MATCHED"
    assert "CONTROL_MATCHED" in selected["reasons"]
    assert status["watch"] == 1
    assert [c["source_asset_id"] for c in selected["controls"]] == [near, far]
    for control in selected["controls"]:
        asset = control["source_asset_id"]
        source = next(q for q in quotes if q.source_asset_id == asset)
        assert control["source_evidence_ids"] == [str(source.id)]
        assert control["listing_url"] == source.payload["data"]["listing_url"]
        assert control["observed_at"] == source.observed_at.isoformat()
        assert control["ingested_at"] == source.ingested_at.isoformat()
        assert control["knowledge_cutoff"] == at.isoformat()
        assert control["metadata_known_at"] <= at.isoformat()
    assert selected["context"]["fees"]["seller_net"] == "9.8"
    assert selected["context"]["offers"]["items"][0]["evidence_id"] == str(offer.id)
    assert decide_context[target]["fee_fields_verified"] is True
    assert decide_context[target]["buy_side_verified"] is True
    assert decide_context[target]["competition_checked"] is True
    assert decide_context[target]["concentration_checked"] is False
    frozen = deepcopy(selected["controls"])
    quotes.reverse()
    metadata.reverse()
    artifacts.clear()
    await cycle(SimpleNamespace(begin=Session), cfg)
    repeated = next(
        a["payload"]
        for a in artifacts
        if a["kind"] == "decision" and a["payload"]["source_asset_id"] == target
    )
    assert repeated["controls"] == frozen

    # Removing only experiment matching must not alter economic signal eligibility.
    baseline = deepcopy(repeated)
    monkeypatch.setattr(service, "freeze_controls", lambda *args, **kwargs: [])
    artifacts.clear()
    unmatched_status = await cycle(SimpleNamespace(begin=Session), cfg)
    unmatched = next(
        a["payload"]
        for a in artifacts
        if a["kind"] == "decision" and a["payload"]["source_asset_id"] == target
    )
    assert unmatched_status["watch"] == 1
    assert unmatched["opportunity"] == baseline["opportunity"] == {"decision": "WATCH"}
    assert unmatched["control_status"] == "UNAVAILABLE"
    assert unmatched["controls"] == []
    assert "CONTROL_UNAVAILABLE" in unmatched["reasons"]
    for key in (
        "evaluation",
        "reference_price",
        "context",
        "evidence_ids",
        "ask",
        "liquidity_decision",
    ):
        assert unmatched[key] == baseline[key]

    # Exact URL remains a separate safety requirement even for a valid signal.
    monkeypatch.setattr(service, "listing_link", lambda *args: (None, None))
    artifacts.clear()
    unavailable_status = await cycle(SimpleNamespace(begin=Session), cfg)
    unavailable = next(
        a["payload"]
        for a in artifacts
        if a["kind"] == "decision" and a["payload"]["source_asset_id"] == target
    )
    assert unavailable_status["watch"] == 0
    assert unavailable["opportunity"]["decision"] == "SKIP"
    assert "EXACT_LISTING_URL_UNAVAILABLE" in unavailable["reasons"]
    assert unavailable["evaluation"] == baseline["evaluation"]
