"""Real PostgreSQL: immutable simulations, as-of visibility and zero source mutations."""

from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.analytics.models import AnalyticsCapacityError
from app.models import (
    CollectionAlias,
    CollectionRow,
    CollectionSnapshot,
    CollectorRun,
    Gift,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    Marketplace,
    PaperOrder,
    PaperPosition,
    PaperTrade,
    Signal,
    SimulationArtifact,
    StrategyRun,
)
from app.repository import analytics_data, persist_simulation, simulation_results
from app.simulation.api import router
from app.simulation.backtest import run_backtest
from app.simulation.models import Strategy
from app.simulation.run import execute
from tests.test_analytics import AT
from tests.test_analytics_repository import analytics_storage  # noqa: F401
from tests.test_simulation import paper_data, simulate  # noqa: F401

pytestmark = pytest.mark.integration
RECORDED = AT + timedelta(hours=1)
RAW_TABLES = (
    "marketplaces",
    "collections",
    "collection_aliases",
    "gifts",
    "gift_aliases",
    "listings",
    "listing_snapshots",
    "gift_attributes",
    "collection_snapshots",
    "collector_runs",
    "sales",
    "offers",
)


async def fingerprint(sessions):
    async with sessions() as s:
        result = {}
        for table in RAW_TABLES:
            # Only digests and counts leave the database; row bodies are never returned.
            row = (
                await s.execute(
                    text(
                        f"SELECT count(*), md5(COALESCE(string_agg(body, '|' ORDER BY body),'')) "
                        f"FROM (SELECT row_to_json(t)::text body FROM {table} t) rows"
                    )
                )
            ).one()
            result[table] = tuple(row)
        return result


@pytest.fixture
async def paper_storage(analytics_storage, paper_data):  # noqa: F811
    engine, sessions, settings = analytics_storage
    data = paper_data
    async with sessions.begin() as s:
        s.add_all(
            [Marketplace(id=source, name=source) for source in ("portals", "tonnel", "telegram")]
        )
        s.add(CollectionRow(id="42", name="Synthetic simulation collection"))
        await s.flush()
        s.add_all(
            [
                CollectionAlias(
                    source=source,
                    source_collection_id=f"route-{source}",
                    collection_id="42",
                    mapping_evidence="synthetic-proof",
                    created_at=AT - timedelta(hours=1),
                )
                for source in ("portals", "tonnel")
            ]
        )
        s.add_all(
            [
                Gift(
                    id=UUID(gid),
                    canonical_key=f"synthetic:{gid}",
                    collection_id="42",
                    number=q.number,
                    collection_verified=True,
                )
                for gid, q in {q.gift_id: q for q in data.quotes}.items()
            ]
        )
        s.add_all(
            [
                CollectorRun(
                    id=UUID(rid), source=q.source, status="partial", started_at=q.observed_at
                )
                for rid, q in {q.run_id: q for q in data.quotes}.items()
            ]
        )
        await s.flush()
        s.add_all(
            [
                Listing(
                    id=UUID(lid),
                    source=q.source,
                    source_listing_id=q.source_listing_id,
                    gift_id=UUID(q.gift_id),
                    collection_id="42",
                    currency="TON",
                    active=False,
                    last_observed_at=AT + timedelta(days=1),
                )
                for lid, q in {q.listing_id: q for q in data.quotes}.items()
            ]
        )
        await s.flush()
        s.add_all(
            [
                ListingSnapshot(
                    id=UUID(q.snapshot_id),
                    listing_id=UUID(q.listing_id),
                    run_id=UUID(q.run_id),
                    currency="TON",
                    status="listed",
                    price=q.price,
                    raw_price=q.price,
                    observed_at=q.observed_at,
                    ingested_at=q.ingested_at,
                    seller="private-test-seller",
                    listing_url=f"https://t.me/nft/Synthetic-{q.number}"
                    if q.source == "telegram"
                    else None,
                    provenance={
                        "source_collection_id": f"route-{q.source}",
                        "mapping_evidence": "synthetic-proof",
                    },
                )
                for q in data.quotes
            ]
        )
        s.add_all(
            [
                GiftAttribute(
                    gift_id=UUID(a.gift_id),
                    source=a.source,
                    kind=a.kind,
                    source_id=f"synthetic-{a.kind}",
                    name=a.name,
                    rarity_permille=a.rarity_permille,
                    observed_at=a.observed_at,
                    ingested_at=a.ingested_at,
                )
                for a in data.attributes
            ]
        )
        s.add_all(
            [
                CollectionSnapshot(
                    collection_id="42",
                    source=scan.source,
                    currency="TON",
                    run_id=UUID(scan.run_id),
                    observed_at=scan.observed_at,
                    ingested_at=scan.ingested_at,
                    complete=False,
                    metrics={},
                    quality={},
                )
                for scan in data.scans
            ]
        )
    return engine, sessions, settings, data


async def save(sessions, data, **strategy):
    result = simulate(data, **strategy)
    async with sessions.begin() as s:
        await persist_simulation(s, result, RECORDED)
    return result


async def test_postgres_history_backtest_and_idempotent_persistence(paper_storage):
    _, sessions, _, fixture = paper_storage
    before = await fingerprint(sessions)
    async with sessions.begin() as s:
        await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        data = await analytics_data(s, "42", "TON", AT + timedelta(seconds=600), AT)
    result = run_backtest(
        data, "42", "TON", AT, AT + timedelta(seconds=600), Strategy(step_seconds=60)
    )
    expected = simulate(fixture)
    assert result.metrics == expected.metrics
    assert [(t.side, t.price, t.timestamp, t.gift_id) for t in result.trades] == [
        (t.side, t.price, t.timestamp, t.gift_id) for t in expected.trades
    ]
    # SQL stores fixed-scale Decimals and its own temporal mapping evidence;
    # IDs hash that exact provenance, so compare decisions rather than hash formatting.
    assert all(e.snapshot_id for t in result.trades for e in t.fill.evidence)
    async with sessions.begin() as s:
        stored = await persist_simulation(s, result, RECORDED)
    async with sessions.begin() as s:
        replay = await persist_simulation(s, result, RECORDED + timedelta(minutes=1))
    assert stored == replay
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(StrategyRun)) == 1
        assert await s.scalar(select(func.count()).select_from(SimulationArtifact)) == 1
        assert await s.scalar(select(func.count()).select_from(PaperOrder)) == 2
        assert await s.scalar(select(func.count()).select_from(PaperPosition)) == 1
        trades = list((await s.scalars(select(PaperTrade))).all())
        assert len(trades) == 2 and all(t.fees is None for t in trades)
        assert all(
            t.execution_evidence["fill"]["actual_execution_confirmed"] is False for t in trades
        )
        signals = list((await s.scalars(select(Signal))).all())
        assert len(signals) == len([s for s in result.signals if s.listing_id])
        assert all("private-test-seller" not in str(s.decomposition) for s in signals)
    assert await fingerprint(sessions) == before


async def test_recorded_at_and_end_gate_all_result_state(paper_storage):
    _, sessions, _, data = paper_storage
    result = await save(sessions, data)
    async with sessions() as s:
        assert await simulation_results(s, result.end) == []
        assert await simulation_results(s, RECORDED - timedelta(microseconds=1)) == []
        assert len(await simulation_results(s, RECORDED)) == 1
    with pytest.raises(ValueError, match="follow_end"):
        async with sessions.begin() as s:
            await persist_simulation(s, result, AT)


@pytest.mark.parametrize(
    "table", ["simulation_artifacts", "signals", "paper_orders", "paper_trades", "strategy_runs"]
)
@pytest.mark.parametrize("action", ["UPDATE", "DELETE"])
async def test_simulation_rows_append_only(paper_storage, table, action):
    _, sessions, _, data = paper_storage
    await save(sessions, data)
    statements = {
        "simulation_artifacts": "currency = currency",
        "signals": "decomposition = decomposition",
        "paper_orders": "state = state",
        "paper_trades": "price = price",
        "strategy_runs": "version = version",
    }
    sql = (
        f"UPDATE {table} SET {statements[table]}" if action == "UPDATE" else f"DELETE FROM {table}"
    )
    with pytest.raises(DBAPIError):
        async with sessions.begin() as s:
            await s.execute(text(sql))


async def test_payload_budget_atomic_rollback(paper_storage):
    _, sessions, _, data = paper_storage
    with pytest.raises(AnalyticsCapacityError, match="artifact"):
        async with sessions.begin() as s:
            await persist_simulation(s, simulate(data), RECORDED, max_bytes=100)
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(StrategyRun)) == 0
        assert await s.scalar(select(func.count()).select_from(Signal)) == 0


async def test_shared_logical_signal_ids_separate_run_rows_and_hypothetical_fees(paper_storage):
    _, sessions, _, data = paper_storage
    plain = await save(sessions, data)
    with_fees = await save(sessions, data, hypothetical_fee_bps=10, hypothetical_flat_fee="0.1")
    assert plain.signals[0].id == with_fees.signals[0].id and plain.id != with_fees.id
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(SimulationArtifact)) == 2
        trades = list((await s.scalars(select(PaperTrade))).all())
        assert sorted(str(t.fees) for t in trades) == ["0.180000000", "0.210000000", "None", "None"]
        assert all("hypothetical_fees" in t.execution_evidence for t in trades)


async def test_all_api_get_endpoints_asof_pagination_no_history_mutations(paper_storage):
    _, sessions, cfg, data = paper_storage
    result = await save(sessions, data)
    before = await fingerprint(sessions)
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for route in ("/signals", "/paper/positions", "/paper/trades", "/backtest/results"):
            past = await c.get(route, params={"as_of": result.end.isoformat()})
            assert past.status_code == 200 and past.json()["items"] == []
            response = await c.get(
                route, params={"as_of": RECORDED.isoformat(), "run_id": result.id, "limit": 1}
            )
            assert response.status_code == 200 and len(response.json()["items"]) == 1
            assert response.json()["simulation_only"]
            assert "private-test-seller" not in response.text
            assert (await c.post(route)).status_code == 405
        detail = await c.get(
            f"/signals/{result.signals[0].id}", params={"as_of": RECORDED.isoformat()}
        )
        assert detail.status_code == 200 and detail.json()["id"] == result.signals[0].id
        assert (
            await c.get(
                f"/signals/{result.signals[0].id}", params={"as_of": result.end.isoformat()}
            )
        ).status_code == 404
        current = await c.get(
            "/signals/current", params={"collection_id": "42", "as_of": AT.isoformat()}
        )
        assert current.status_code == 200 and current.json()["items"]
        for s in current.json()["items"]:
            detail = await c.get(
                f"/signals/{s['id']}", params={"collection_id": "42", "as_of": AT.isoformat()}
            )
            assert detail.status_code == 200 and detail.json() == s
        assert (await c.get("/signals/current")).status_code == 422
        assert (
            await c.get("/signals", params={"as_of": "2030-01-01T00:00:00Z"})
        ).status_code == 422
        assert (await c.get("/signals", params={"as_of": "2026-10-10T12:00:00"})).status_code == 422
    assert await fingerprint(sessions) == before


async def test_api_capacity_fails_explicitly_and_run_filter_resolves(paper_storage):
    _, sessions, cfg, data = paper_storage
    result = await save(sessions, data)
    await save(sessions, data, mode="conservative")
    app = FastAPI()
    app.include_router(router(sessions, cfg.model_copy(update={"simulation_read_max_runs": 1})))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.get("/backtest/results", params={"as_of": RECORDED.isoformat()})
        assert response.status_code == 503
        assert response.json()["detail"] == "simulation_capacity_exceeded_use_run_filter"
        assert (
            await c.get(
                "/backtest/results", params={"as_of": RECORDED.isoformat(), "run_id": result.id}
            )
        ).status_code == 200


async def test_explicit_local_runner_no_collectors_and_preserves_source_history(paper_storage):
    _, sessions, cfg, _ = paper_storage
    before = await fingerprint(sessions)
    stored = await execute(
        "42", "TON", AT, AT + timedelta(seconds=600), Strategy(step_seconds=60), cfg
    )
    assert stored.result.metrics["simulated_entries"].value == 1
    assert stored.recorded_at > stored.result.end
    assert await fingerprint(sessions) == before
