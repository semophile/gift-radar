"""Phase 5 on isolated PostgreSQL: research never mutates input history."""

from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.analytics.models import AnalyticsCapacityError
from app.models import CollectionSnapshot, CollectorRun, ListingSnapshot, ResearchArtifact
from app.repository import (
    analytics_data,
    collector_status,
    dataset_growth,
    persist_research,
    research_reports,
)
from app.research.api import router
from app.research.run import execute
from tests.test_analytics import AT
from tests.test_analytics_repository import analytics_storage  # noqa: F401
from tests.test_research import policy, research_data, study  # noqa: F401
from tests.test_simulation import paper_data  # noqa: F401
from tests.test_simulation_repository import RECORDED, fingerprint, paper_storage  # noqa: F401

pytestmark = pytest.mark.integration
END = AT + timedelta(seconds=1201)


@pytest.fixture
async def research_storage(paper_storage, research_data):  # noqa: F811
    engine, sessions, cfg, _ = paper_storage
    quotes = [q for q in research_data.quotes if q.observed_at > AT + timedelta(seconds=600)]
    async with sessions.begin() as s:
        s.add_all(
            [
                CollectorRun(
                    id=UUID(rid), source=q.source, status="partial", started_at=q.observed_at
                )
                for rid, q in {q.run_id: q for q in quotes}.items()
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
                    provenance={
                        "source_collection_id": f"route-{q.source}",
                        "mapping_evidence": "synthetic-proof",
                    },
                )
                for q in quotes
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
                for scan in research_data.scans
                if scan.observed_at > AT + timedelta(seconds=600)
            ]
        )
    return engine, sessions, cfg, research_data


async def saved(sessions, data):
    report = study(data)
    async with sessions.begin() as s:
        await persist_research(s, report, RECORDED)
    return report


async def test_postgres_research_reads_history_persists_once_and_preserves_all_inputs(
    research_storage,
):
    _, sessions, _, fixture = research_storage
    before = await fingerprint(sessions)
    async with sessions.begin() as s:
        await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        data = await analytics_data(s, "42", "TON", END, AT)
    report, expected = study(data), study(fixture)
    assert (
        report.calibration_trials[0].paper_metrics == expected.calibration_trials[0].paper_metrics
    )
    assert (
        report.calibration_trials[0].diagnostics.funnel
        == expected.calibration_trials[0].diagnostics.funnel
    )
    async with sessions.begin() as s:
        assert await persist_research(s, report, RECORDED) == RECORDED
    async with sessions.begin() as s:
        assert await persist_research(s, report, RECORDED + timedelta(seconds=1)) == RECORDED
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ResearchArtifact)) == 1
        assert (await research_reports(s, RECORDED))[0]["result"] == report
        assert await research_reports(s, RECORDED - timedelta(microseconds=1)) == []
    assert await fingerprint(sessions) == before


@pytest.mark.parametrize(
    "statement", ["UPDATE research_artifacts SET payload=payload", "DELETE FROM research_artifacts"]
)
async def test_research_artifacts_are_append_only(research_storage, statement):
    _, sessions, _, data = research_storage
    await saved(sessions, data)
    with pytest.raises(DBAPIError):
        async with sessions.begin() as s:
            await s.execute(text(statement))


async def test_capacity_and_identity_conflicts_rollback(research_storage):
    _, sessions, _, data = research_storage
    result = study(data)
    with pytest.raises(AnalyticsCapacityError, match="artifact"):
        async with sessions.begin() as s:
            await persist_research(s, result, RECORDED, max_bytes=100)
    with pytest.raises(ValueError, match="follow_end"):
        async with sessions.begin() as s:
            await persist_research(s, result, AT)
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ResearchArtifact)) == 0
    await saved(sessions, data)
    with pytest.raises(ValueError, match="identity_conflict"):
        async with sessions.begin() as s:
            await persist_research(
                s, result.model_copy(update={"dataset_digest": "different"}), RECORDED
            )


async def test_get_api_asof_sections_no_private_data_or_mutation(research_storage):
    _, sessions, cfg, data = research_storage
    result = await saved(sessions, data)
    before = await fingerprint(sessions)
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    query = {"as_of": RECORDED.isoformat(), "collection_id": "42"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        paths = [
            "/research/collector-status",
            "/research/discovery-status",
            "/research/dataset-growth",
            "/research/reports",
            "/research/dashboard",
            f"/research/reports/{result.id}",
        ]
        paths += [
            f"/research/reports/{result.id}/{part}"
            for part in (
                "rejection-funnel",
                "threshold-sweep",
                "walk-forward",
                "paper-performance",
                "signal-counts",
                "sufficiency",
            )
        ]
        for path in paths:
            r = await c.get(path, params=query)
            assert r.status_code == 200, r.text
            assert "private-test-seller" not in r.text
            assert (await c.post(path, params=query)).status_code == 405
        growth = (await c.get("/research/dataset-growth", params=query)).json()
        assert growth["total_snapshots"] == 154 and growth["counts_are_observations_not_sales"]
        assert len(growth["verified_market_scopes"]) == 2
        detail = (
            await c.get(f"/research/reports/{result.id}/paper-performance", params=query)
        ).json()["result"]
        assert detail["evaluated_variant"] == result.walk_forward.evaluated_variant
        assert detail["validation"]["real_net_profit"]["value"] is None
        assert (
            await c.get(f"/research/reports/{result.id}", params={"as_of": END.isoformat()})
        ).status_code == 404
        assert (await c.get(f"/research/reports/{uuid4()}", params=query)).status_code == 404
        assert (
            await c.get(f"/research/reports/{result.id}/invalid", params=query)
        ).status_code == 404
        for bad in (
            {"as_of": "2030-01-01T00:00:00Z"},
            {"as_of": "2026-10-10T12:00:00"},
            {"collection_id": "guess"},
            {"limit": 0},
        ):
            assert (await c.get("/research/reports", params=bad)).status_code == 422
    assert await fingerprint(sessions) == before


async def test_delayed_ingestion_never_makes_old_data_fresh_or_leaks_future(research_storage):
    _, sessions, cfg, data = research_storage
    q = data.quotes[0]
    async with sessions.begin() as s:
        s.add(
            ListingSnapshot(
                listing_id=UUID(q.listing_id),
                run_id=UUID(q.run_id),
                currency="TON",
                status="listed",
                price=q.price,
                observed_at=AT - timedelta(hours=4),
                ingested_at=RECORDED - timedelta(seconds=1),
            )
        )
    async with sessions() as s:
        status = await collector_status(s, cfg, RECORDED)
        assert status["portals"]["last_data_ingested_at"] == RECORDED - timedelta(seconds=1)
        assert status["portals"]["data_stale"] and status["portals"]["data_age_seconds"] > 900
        growth = await dataset_growth(s, AT, AT - timedelta(hours=1), "42")
        assert growth["total_snapshots"] == 7
        assert not status["telegram"]["worker_alive"]


async def test_explicit_runner_starts_no_clients_and_changes_no_source_rows(
    research_storage, monkeypatch
):
    _, sessions, cfg, _ = research_storage
    before = await fingerprint(sessions)

    def forbidden(*args):
        raise AssertionError("Research must not construct clients")

    for name in ("TelegramAdapter", "PortalsAdapter", "TonnelAdapter"):
        monkeypatch.setattr(f"app.main.{name}", forbidden)
    result = await execute("42", "TON", AT, AT + timedelta(seconds=600), END, policy(), cfg)
    assert result.calibration_trials[0].hypothetical_fills == 1
    assert await fingerprint(sessions) == before


async def test_api_storage_errors_expose_only_safe_codes(research_storage, monkeypatch):
    _, sessions, cfg, _ = research_storage

    async def failed(*args, **kwargs):
        raise RuntimeError("synthetic-secret-do-not-show")

    monkeypatch.setattr("app.research.api.collector_status", failed)
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.get("/research/collector-status")
        assert r.status_code == 503 and r.json() == {"detail": "research_storage_unavailable"}
