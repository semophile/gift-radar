"""Dedicated PostgreSQL: durable native global history, retry and watermark safety."""

from copy import deepcopy
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.domain import utcnow
from app.flip.storage import FlipArtifact
from app.getgems import history_fact, history_scope, quote_fact
from app.getgems_flow import service
from app.models import MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import persist_market_evidence
from tests.test_getgems_postgres import event
from tests.test_getgems_postgres import evidence_storage as getgems_storage

evidence_storage = getgems_storage

pytestmark = pytest.mark.integration
ENDPOINT = "/v1/nfts/history/gifts"
SCOPE = "history:global_durable"


class Client:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    async def read(self, path, **params):
        self.calls.append((path, params))
        items, cursor = self.pages.pop(0)
        return {
            "status": "OK",
            "payload": {
                "success": True,
                "response": {"items": items, "cursor": cursor},
            },
        }


class Adapter:
    def __init__(self, pages):
        self.client = Client(pages)


async def state(sessions):
    async with sessions() as session:
        row = await session.get(MarketplaceCheckpoint, ("getgems", SCOPE))
        return dict(row.state)


async def test_global_native_collections_restart_fixed_window_and_overlap(evidence_storage):
    _, sessions, cfg = evidence_storage
    cfg = cfg.model_copy(update={"getgems_pages_per_scope": 1})
    at = utcnow()
    row = event(at)
    first = Adapter([([row], "page-two")])
    result = await history_scope(first, sessions, cfg, SCOPE, ENDPOINT, at)
    assert result["added"] == 1 and result["backfill_pending"]
    prior = await state(sessions)
    assert prior["completed_through"] is None and prior["after"] == "page-two"
    # Restart with a later wall clock must retain original fixed min/max.
    second = Adapter([([row], None)])
    result = await history_scope(second, sessions, cfg, SCOPE, ENDPOINT, at + timedelta(minutes=5))
    params = second.client.calls[0][1]
    assert params["after"] == "page-two"
    assert params["min_time"] == prior["min_time"]
    assert params["max_time"] == prior["max_time"]
    assert result["added"] == 0 and not result["backfill_pending"]
    done = await state(sessions)
    assert done["completed_through"] == prior["max_time"]
    assert done["watermark"] == done["completed_through"] - 60000
    third = Adapter([([row], None)])
    await history_scope(third, sessions, cfg, SCOPE, ENDPOINT, at + timedelta(minutes=10))
    assert third.client.calls[0][1]["min_time"] == done["watermark"]
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 1


async def test_rejected_page_cannot_advance_cursor_or_completion(evidence_storage):
    _, sessions, cfg = evidence_storage
    cfg = cfg.model_copy(update={"getgems_pages_per_scope": 1})
    at = utcnow()
    good = event(at)
    invalid = {**good, "time": "invalid"}
    adapter = Adapter([([good, invalid], "must-not-commit")])
    result = await history_scope(adapter, sessions, cfg, SCOPE, ENDPOINT, at)
    saved = await state(sessions)
    assert result["rejected"] == 1 and result["backfill_pending"]
    assert saved["after"] is None and saved["completed_through"] is None
    assert saved["blocked_reason"] == "HISTORY_RECORDS_REJECTED"
    assert len(saved["rejection_digests"]) == 1
    assert "invalid" not in str(saved)
    # Repair retries the same page; accepted immutable records are not duplicated.
    repaired = Adapter([([good], None)])
    result = await history_scope(repaired, sessions, cfg, SCOPE, ENDPOINT, at)
    assert result["added"] == 0 and result["rejected"] == 0
    assert (await state(sessions))["completed_through"] == saved["max_time"]


async def test_final_rejected_page_preserves_prior_completed_watermark(evidence_storage):
    _, sessions, cfg = evidence_storage
    cfg = cfg.model_copy(update={"getgems_pages_per_scope": 1})
    at = utcnow()
    await history_scope(Adapter([([], None)]), sessions, cfg, SCOPE, ENDPOINT, at)
    completed = await state(sessions)
    result = await history_scope(
        Adapter([([{"bad": True}], None)]),
        sessions,
        cfg,
        SCOPE,
        ENDPOINT,
        at + timedelta(minutes=1),
    )
    assert result["blocked_reason"] == "HISTORY_RECORDS_REJECTED"
    saved = await state(sessions)
    assert saved["completed_through"] == completed["completed_through"]
    assert saved["watermark"] == completed["watermark"]


async def test_shadow_cycle_serializes_decimal_and_preserves_immutable_history(
    evidence_storage,
    monkeypatch,
):
    _, sessions, cfg = evidence_storage
    cfg = cfg.model_copy(
        update={
            "getgems_liquidity_shadow_enabled": True,
            "getgems_liquidity_enabled": False,
            "getgems_liquidity_policy": {},
            "analytics_stale_seconds": 3600,
        }
    )
    observed = utcnow() - timedelta(minutes=15)
    sold = history_fact(event(observed), observed, ENDPOINT)
    quote = quote_fact(
        {
            "address": "EQ" + "C" * 46,
            "collectionAddress": "EQ" + "B" * 46,
            "sale": {"type": "FixPriceSale", "currency": "TON", "fullPrice": "2500000000"},
        },
        observed,
        "/v1/nfts/offchain/on-sale/gifts",
        "listing_quote",
        1,
    )
    # Historical synthetic knowledge is established before both cycle cutoffs.
    for fact in (sold, quote):
        fact["ingested_at"] = observed + timedelta(seconds=1)
    async with sessions.begin() as session:
        assert await persist_market_evidence(session, [sold, quote]) == 2
    async with sessions() as session:
        source_before = [
            (row.id, deepcopy(row.payload), row.observed_at, row.ingested_at)
            for row in (
                await session.scalars(select(MarketplaceEvidence).order_by(MarketplaceEvidence.id))
            ).all()
        ]
    cutoff = observed + timedelta(minutes=1)
    monkeypatch.setattr(service, "utcnow", lambda: cutoff)
    first = await service.cycle(sessions, cfg)
    assert first["decisions"] == 1 and first["watch"] == 0
    assert first["policy_status"] == "NOT_CALIBRATED"
    assert first["projections"][0]["windows"]["7d"]["known_priced_volume"] == "5"
    async with sessions() as session:
        original = await session.scalar(
            select(FlipArtifact).where(
                FlipArtifact.kind == "decision",
                FlipArtifact.version == service.VERSION,
            )
        )
        original_id, original_payload = original.id, deepcopy(original.payload)
        assert original_payload["ask"] == "2.5"
        assert original_payload["opportunity"]["decision"] == "SKIP"
        assert original_payload["execution_confirmed"] is False
        assert original_payload["basis"] == "getgems_provider_liquidity"
        assert original_payload["liquidity"]["windows"]["7d"]["price_distribution"]["p50"] == "5"
    cutoff += timedelta(minutes=6)
    second = await service.cycle(sessions, cfg)
    assert second["decisions"] == 1 and second["watch"] == 0
    async with sessions() as session:
        unchanged = await session.get(FlipArtifact, original_id)
        assert unchanged.payload == original_payload
        assert (
            await session.scalar(
                select(func.count())
                .select_from(FlipArtifact)
                .where(
                    FlipArtifact.kind == "decision",
                    FlipArtifact.version == service.VERSION,
                )
            )
            == 2
        )
        source_after = [
            (row.id, deepcopy(row.payload), row.observed_at, row.ingested_at)
            for row in (
                await session.scalars(select(MarketplaceEvidence).order_by(MarketplaceEvidence.id))
            ).all()
        ]
        assert source_after == source_before


async def test_typed_sold_backfill_restart_keeps_closed_24h_window(evidence_storage):
    _, sessions, cfg = evidence_storage
    cfg = cfg.model_copy(update={"getgems_pages_per_scope": 1})
    at = utcnow()
    scope = "history:global_sold_backfill"
    window = (int((at - timedelta(hours=24)).timestamp() * 1000), int(at.timestamp() * 1000))
    sold = event(at)
    first = Adapter([([sold], "sold-page-two")])
    result = await history_scope(
        first, sessions, cfg, scope, ENDPOINT, at, types=("sold",), initial_window=window
    )
    assert result["added"] == 1 and result["backfill_pending"]
    async with sessions() as session:
        checkpoint = await session.get(MarketplaceCheckpoint, ("getgems", scope))
        prior = dict(checkpoint.state)
    assert prior["requested_types"] == ["sold"]
    assert (prior["min_time"], prior["max_time"]) == window
    assert prior["completed_through"] is None
    assert prior["after"] == "sold-page-two"
    second = Adapter([([sold], None)])
    later = at + timedelta(hours=2)
    different_window = (
        int((later - timedelta(hours=24)).timestamp() * 1000),
        int(later.timestamp() * 1000),
    )
    done = await history_scope(
        second,
        sessions,
        cfg,
        scope,
        ENDPOINT,
        later,
        types=("sold",),
        initial_window=different_window,
    )
    params = second.client.calls[0][1]
    assert params["after"] == "sold-page-two"
    assert params["types"] == ["sold"]
    assert (params["min_time"], params["max_time"]) == window
    assert done["added"] == 0 and not done["backfill_pending"]
    async with sessions() as session:
        checkpoint = await session.get(MarketplaceCheckpoint, ("getgems", scope))
        assert checkpoint.state["completed_through"] == window[1]
        assert checkpoint.state["provider_window_exhausted"] is True
        assert checkpoint.state["partial"] is True
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 1
    with pytest.raises(ValueError, match="history_checkpoint_types_conflict"):
        await history_scope(
            Adapter([]),
            sessions,
            cfg,
            scope,
            ENDPOINT,
            later,
            types=("transfer",),
            initial_window=window,
        )


@pytest.mark.parametrize("violation", ["wrong_type", "before_window", "after_window"])
async def test_typed_sold_backfill_rejected_page_holds_cursor_and_watermark(
    evidence_storage,
    violation,
):
    _, sessions, cfg = evidence_storage
    cfg = cfg.model_copy(update={"getgems_pages_per_scope": 1})
    at = utcnow()
    scope = "history:global_sold_backfill"
    window = (int((at - timedelta(hours=24)).timestamp() * 1000), int(at.timestamp() * 1000))
    await history_scope(
        Adapter([([event(at)], "resume-this-page")]),
        sessions,
        cfg,
        scope,
        ENDPOINT,
        at,
        types=("sold",),
        initial_window=window,
    )
    async with sessions() as session:
        prior = dict((await session.get(MarketplaceCheckpoint, ("getgems", scope))).state)
    invalid = event(at)
    invalid["hash"] = "b" * 64
    if violation == "wrong_type":
        invalid["typeData"] = {"type": "transfer"}
    else:
        occurred = (
            at - timedelta(hours=25) if violation == "before_window" else at + timedelta(seconds=1)
        )
        invalid["time"] = occurred.isoformat()
        invalid["timestamp"] = int(occurred.timestamp() * 1000)
    # at + 1 minute makes after-window an otherwise valid provider event clock.
    rejected = await history_scope(
        Adapter([([invalid], "must-not-advance")]),
        sessions,
        cfg,
        scope,
        ENDPOINT,
        at + timedelta(minutes=1),
        types=("sold",),
        initial_window=window,
    )
    assert rejected["rejected"] == 1
    assert rejected["blocked_reason"] == "HISTORY_RECORDS_REJECTED"
    async with sessions() as session:
        saved = dict((await session.get(MarketplaceCheckpoint, ("getgems", scope))).state)
        assert saved["after"] == prior["after"]
        assert saved["watermark"] == prior["watermark"]
        assert saved["completed_through"] == prior["completed_through"]
        assert (saved["min_time"], saved["max_time"]) == window
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 1
    repaired = await history_scope(
        Adapter([([event(at)], None)]),
        sessions,
        cfg,
        scope,
        ENDPOINT,
        at + timedelta(minutes=2),
        types=("sold",),
        initial_window=window,
    )
    assert repaired["added"] == 0 and not repaired["backfill_pending"]
    async with sessions() as session:
        saved = (await session.get(MarketplaceCheckpoint, ("getgems", scope))).state
        assert saved["completed_through"] == window[1]


async def test_actor_backfill_clocks_do_not_leak_or_double_count_sold(evidence_storage):
    from app.getgems_flow.metrics import project

    _, sessions, _ = evidence_storage
    now = utcnow()
    historical = event(now - timedelta(hours=1))
    first = history_fact(historical, now - timedelta(minutes=10), ENDPOINT)
    first["ingested_at"] = now - timedelta(minutes=9)
    with_actors = deepcopy(historical)
    with_actors["typeData"].update(oldOwner="0:" + "1" * 64, newOwner="0:" + "2" * 64)
    corrected = history_fact(with_actors, now - timedelta(minutes=5), ENDPOINT)
    corrected["ingested_at"] = now - timedelta(minutes=4)
    assert first["payload"]["provider_event_key"] == corrected["payload"]["provider_event_key"]
    assert first["record_key"] != corrected["record_key"]
    async with sessions.begin() as session:
        assert await persist_market_evidence(session, [first, corrected]) == 2
        assert await persist_market_evidence(session, [first, corrected]) == 0

    async def projection(cutoff):
        async with sessions() as session:
            rows, capped = await service.read_rows(session, "history_sold", cutoff, days=1, cap=10)
        assert capped is False
        return project(
            tuple(service.event(row) for row in rows),
            historical["collectionAddress"],
            "TON",
            cutoff,
            minimum_sample=2,
        )["windows"]["24h"]

    # Event occurred two hours ago; neither old event time nor observed time unlocks it
    # until actual ingestion. Later actor enrichment must not rewrite earlier diversity.
    before = await projection(now - timedelta(minutes=9, seconds=30))
    assert before["sales_count"] == 0
    original = await projection(now - timedelta(minutes=8))
    assert original["sales_count"] == 1
    assert original["buyers"]["unique_known"] is None
    before_actor_ingestion = await projection(now - timedelta(minutes=4, seconds=30))
    assert before_actor_ingestion["sales_count"] == 1
    assert before_actor_ingestion["buyers"]["unique_known"] is None
    enriched = await projection(now)
    assert enriched["sales_count"] == 1
    assert enriched["buyers"]["unique_known"] == 1
    assert enriched["known_priced_volume"] == 5
    assert enriched["execution_confirmed"] is False
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 2
