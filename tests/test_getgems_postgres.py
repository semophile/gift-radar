"""Native PostgreSQL clocks, replay dedupe, cursor recovery and append-only evidence."""

import os
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.getgems import evidence_cycle, history_fact, history_scope, router
from app.models import Base, CollectorRun, MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import persist_market_evidence, save_market_checkpoint


def event(at):
    occurred = at - timedelta(hours=1)
    return {
        "address": "EQ" + "A" * 46,
        "collectionAddress": "EQ" + "B" * 46,
        "name": "Fresh Socks #42",
        "time": occurred.isoformat(),
        "timestamp": int(occurred.timestamp() * 1000),
        "lt": "12345",
        "hash": "a" * 64,
        "isOffchain": False,
        "typeData": {"type": "sold", "currency": "TON", "price": "5", "priceNano": "5000000000"},
    }


pytestmark = pytest.mark.integration


@pytest.fixture
async def evidence_storage():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test DB required")
    assert make_url(url).database.endswith("_test"), "Never clear the live database"
    cfg = Settings(_env_file=None, database_url=url, collectors_enabled=False, getgems_enabled=True)
    engine, sessions = database(cfg)
    async with engine.begin() as conn:
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert "marketplace_evidence" in tables, "Apply migrations to dedicated test DB"
        names = ", ".join('"' + name + '"' for name in Base.metadata.tables)
        await conn.execute(text("TRUNCATE TABLE " + names + " CASCADE"))
    yield engine, sessions, cfg
    await engine.dispose()


async def test_replay_preserves_first_knowledge_and_history_is_immutable(evidence_storage):
    engine, sessions, cfg = evidence_storage
    at = utcnow() - timedelta(minutes=5)
    fact = history_fact(event(at), at, "/v1/nfts/history/gifts")
    async with sessions.begin() as session:
        assert await persist_market_evidence(session, [fact]) == 1
    async with sessions.begin() as session:
        later = {**fact, "observed_at": utcnow(), "ingested_at": utcnow()}
        assert await persist_market_evidence(session, [later]) == 0
        saved = await session.scalar(select(MarketplaceEvidence))
        assert saved.observed_at == at
        assert saved.payload["execution_confirmed"] is False
    with pytest.raises(DBAPIError):
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE marketplace_evidence SET payload='{}'"))
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 1


async def test_backfill_not_visible_before_ingestion_and_asof_reads_are_zero_mutation(
    evidence_storage,
):
    engine, sessions, cfg = evidence_storage
    at = utcnow() - timedelta(minutes=5)
    fact = history_fact(event(at), at, "/v1/nfts/history/gifts")
    async with sessions.begin() as session:
        await persist_market_evidence(session, [fact])
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        old = await client.get(
            "/getgems/status", params={"as_of": (at + timedelta(seconds=1)).isoformat()}
        )
        assert old.status_code == 200
        assert old.json()["provider_reported_sold"] == 0
        current = await client.get("/getgems/status")
        assert current.json()["provider_reported_sold"] == 1
        assert current.json()["confirmed_executions"] == 0
        assert current.json()["complete"] is False
        assert (await client.get("/getgems/evidence")).status_code == 200
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 1


async def test_checkpoint_persists_partial_cursor_without_rewriting_evidence(evidence_storage):
    engine, sessions, cfg = evidence_storage
    at = utcnow()
    state = {"after": "safe-native-cursor", "partial": True, "min_time": 1, "max_time": 2}
    async with sessions.begin() as session:
        await save_market_checkpoint(session, "getgems", "history:test", state, at)
    async with sessions() as session:
        saved = await session.get(MarketplaceCheckpoint, ("getgems", "history:test"))
        assert saved.state == state
    async with sessions.begin() as session:
        await save_market_checkpoint(
            session, "getgems", "history:test", {**state, "after": None}, utcnow()
        )
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 0


async def test_empty_page_with_cursor_remains_partial_and_repeated_cursor_cannot_advance(
    evidence_storage,
):
    engine, sessions, cfg = evidence_storage
    cfg = cfg.model_copy(update={"getgems_pages_per_scope": 1})

    class Client:
        async def read(self, path, **params):
            return {
                "status": "OK",
                "payload": {"success": True, "response": {"items": [], "cursor": "native-cursor"}},
            }

    class Adapter:
        client = Client()

    at = utcnow()
    endpoint = "/v1/collection/history/" + "EQ" + "B" * 46
    result = await history_scope(Adapter(), sessions, cfg, "history:test", endpoint, at)
    assert result["backfill_pending"] is True
    async with sessions() as session:
        checkpoint = await session.get(MarketplaceCheckpoint, ("getgems", "history:test"))
        prior = dict(checkpoint.state)
        assert prior["watermark"] is None
        assert prior["after"] == "native-cursor"
    with pytest.raises(ValueError, match="cursor_loop"):
        await history_scope(Adapter(), sessions, cfg, "history:test", endpoint, utcnow())
    async with sessions() as session:
        checkpoint = await session.get(MarketplaceCheckpoint, ("getgems", "history:test"))
        assert checkpoint.state == prior


async def test_getgems_outage_leaves_other_collector_untouched(evidence_storage):
    engine, sessions, cfg = evidence_storage
    async with sessions.begin() as session:
        session.add(
            CollectorRun(source="telegram", status="success", ended_at=utcnow(), records_seen=12)
        )

    class Client:
        async def read(self, path, **params):
            return {"status": "READ_UNAVAILABLE", "payload": None}

        def rate_state(self):
            return {"cooldown_until_epoch_seconds": 0.0}

    class Adapter:
        client = Client()

    result = await evidence_cycle(Adapter(), sessions, cfg)
    assert result["status"] == "DEGRADED"
    assert result["execution_confirmed"] is False
    async with sessions() as session:
        record = await session.scalar(select(CollectorRun).where(CollectorRun.source == "telegram"))
        assert record.status == "success" and record.records_seen == 12


async def test_corrected_sold_has_two_revisions_but_one_reported_sale(evidence_storage):
    engine, sessions, cfg = evidence_storage
    at = utcnow() - timedelta(minutes=1)
    row = event(at)
    first = history_fact(row, at, "/v1/nfts/history/gifts")
    row["typeData"]["price"] = "6"
    row["typeData"]["priceNano"] = "6000000000"
    corrected = history_fact(row, at, "/v1/nfts/history/gifts")
    async with sessions.begin() as session:
        assert await persist_market_evidence(session, [first, corrected]) == 2
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        value = (await client.get("/getgems/status")).json()
        assert value["records"] == 2
        assert value["provider_reported_sold"] == 1


async def test_runtime_read_indexes_are_valid(evidence_storage):
    _, sessions, _ = evidence_storage
    names = {
        "ix_marketplace_evidence_status_clock",
        "ix_watch_event_latest_clock",
        "ix_learning_pending_clock",
    }
    async with sessions() as s:
        rows = (
            await s.execute(
                text("""
            SELECT c.relname,i.indisvalid FROM pg_index i
            JOIN pg_class c ON c.oid=i.indexrelid
            WHERE c.relname IN ('ix_marketplace_evidence_status_clock',
              'ix_watch_event_latest_clock','ix_learning_pending_clock')
        """)
            )
        ).all()
        assert {row[0] for row in rows} == names
        assert all(row[1] for row in rows)
        options = (
            await s.execute(
                text("""
            SELECT relname,reloptions FROM pg_class
            WHERE relname IN ('listing_snapshots','marketplace_evidence',
              'learning_artifacts','value_watch_state_events')
        """)
            )
        ).all()
        assert len(options) == 4
        for _, values in options:
            assert "autovacuum_vacuum_insert_scale_factor=0.005" in values
