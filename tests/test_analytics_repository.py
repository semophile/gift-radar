"""Analytics contract on real PostgreSQL, in a dedicated *_test database only."""

import asyncio
import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import make_url

from app.analytics.api import router
from app.analytics.engine import View
from app.analytics.history import history
from app.analytics.models import AnalyticsCapacityError, Dataset, Filters, Policy
from app.config import Settings
from app.db import database
from app.main import create_app
from app.models import (
    Base,
    CollectionAlias,
    CollectionRow,
    CollectionSnapshot,
    CollectorRun,
    Gift,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    Marketplace,
)
from app.repository import analytics_data
from app.scheduler import LOCK_KEYS, scheduled_once
from tests.test_analytics import AT, target

pytestmark = pytest.mark.integration


@pytest.fixture
async def analytics_storage():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL must select a migrated PostgreSQL *_test database")
    if not make_url(url).database.endswith("_test"):
        pytest.fail("Refusing to clear a database without _test suffix")
    cfg = Settings(_env_file=None, database_url=url, collectors_enabled=False)
    engine, sessions = database(cfg)
    async with engine.begin() as conn:
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert "alembic_version" in tables
        names = ", ".join(f'"{name}"' for name in Base.metadata.tables)
        await conn.execute(text(f"TRUNCATE TABLE {names} CASCADE"))
    yield engine, sessions, cfg
    await engine.dispose()


@pytest.fixture
async def seeded(analytics_storage):
    engine, sessions, cfg = analytics_storage
    content = await asyncio.to_thread(
        Path("tests/fixtures/analytics-observations.json").read_text, encoding="utf-8"
    )
    data = Dataset.model_validate_json(content)
    async with sessions.begin() as session:
        session.add_all(
            [Marketplace(id=source, name=source) for source in ("portals", "tonnel", "telegram")]
        )
        session.add_all([CollectionRow(id=c, name=f"Synthetic {c}") for c in ("42", "43")])
        await session.flush()
        session.add_all(
            [
                CollectionAlias(
                    source=s,
                    source_collection_id=f"route-{s}",
                    collection_id="42",
                    mapping_evidence="synthetic-proof",
                    created_at=AT - timedelta(hours=1),
                )
                for s in ("portals", "tonnel")
            ]
        )
        gifts = {q.gift_id: q for q in data.quotes}
        session.add_all(
            [
                Gift(
                    id=UUID(gid),
                    canonical_key=f"synthetic:{gid}",
                    collection_id=q.collection_id,
                    number=q.number,
                    collection_verified=True,
                )
                for gid, q in gifts.items()
            ]
        )
        runs = {q.run_id: q for q in data.quotes}
        session.add_all(
            [
                CollectorRun(
                    id=UUID(rid), source=q.source, started_at=q.observed_at, status="partial"
                )
                for rid, q in runs.items()
            ]
        )
        await session.flush()
        listings = {q.listing_id: q for q in data.quotes}
        # Current mutable projections deliberately disagree with historical observations.
        session.add_all(
            [
                Listing(
                    id=UUID(lid),
                    source=q.source,
                    source_listing_id=q.source_listing_id,
                    gift_id=UUID(q.gift_id),
                    collection_id=q.collection_id,
                    currency=q.currency,
                    active=False,
                    last_observed_at=AT + timedelta(days=1),
                )
                for lid, q in listings.items()
            ]
        )
        await session.flush()
        session.add_all(
            [
                ListingSnapshot(
                    listing_id=UUID(q.listing_id),
                    run_id=UUID(q.run_id),
                    currency=q.currency,
                    status=q.status,
                    price=q.price,
                    raw_price=q.price,
                    observed_at=q.observed_at,
                    ingested_at=q.ingested_at,
                    listing_url=f"https://t.me/nft/Synthetic-{q.number}"
                    if q.source == "telegram"
                    else None,
                    seller="synthetic-private-must-not-leak",
                    provenance={
                        "source_collection_id": f"route-{q.source}",
                        "mapping_evidence": "synthetic-proof",
                    },
                )
                for q in data.quotes
            ]
        )
        session.add_all(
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
        session.add_all(
            [
                CollectionSnapshot(
                    source=s.source,
                    collection_id=s.collection_id,
                    currency=s.currency,
                    complete=s.complete,
                    run_id=UUID(s.run_id),
                    metrics={},
                    quality={},
                    observed_at=s.observed_at,
                    ingested_at=s.ingested_at,
                )
                for s in data.scans
            ]
        )
    return engine, sessions, cfg, data


async def load(sessions, **kwargs):
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        return await analytics_data(session, "42", "TON", AT, **kwargs)


async def test_current_read_ignores_today_projection_and_excludes_late_data(seeded):
    _, sessions, _, fixture = seeded
    data = await load(sessions)
    actual, expected = (
        View(data, "42", "TON", AT).current(),
        View(fixture, "42", "TON", AT).current(),
    )
    assert actual == expected
    assert len(data.quotes) == 9  # latest facts include tombstone, not future/late rows
    assert all(q.number not in (6, 7) for q in data.quotes)


async def test_history_baseline_carry_in_and_as_of_on_both_clocks(seeded):
    _, sessions, _, fixture = seeded
    start = AT - timedelta(seconds=600)
    data = await load(sessions, start=start)
    filters = Filters(gift_id=target(fixture).gift_id)
    assert history(data, "42", "TON", AT, start, Policy(), filters) == history(
        fixture, "42", "TON", AT, start, Policy(), filters
    )
    async with sessions() as session:
        past = await analytics_data(session, "42", "TON", AT - timedelta(seconds=61))
    assert (
        View(past, "42", "TON", AT - timedelta(seconds=61), filters=filters).current().floor.value
        == 70
    )


async def test_mapping_created_later_never_leaks_to_past(seeded):
    _, sessions, _, fixture = seeded
    # A new mapped route is available after the historical snapshot, even though
    # the current Gift projection already has collection_verified=true.
    q = target(fixture)
    run_id, listing_id = uuid4(), uuid4()
    async with sessions.begin() as session:
        session.add(CollectorRun(id=run_id, source="portals", status="partial"))
        session.add(
            CollectionAlias(
                source="portals",
                source_collection_id="late-route",
                collection_id="42",
                mapping_evidence="late-proof",
                created_at=AT + timedelta(seconds=1),
            )
        )
        session.add(
            Listing(
                id=listing_id,
                source="portals",
                source_listing_id="late-proof-id",
                gift_id=UUID(q.gift_id),
                collection_id="42",
                currency="TON",
                last_observed_at=AT - timedelta(seconds=2),
            )
        )
        await session.flush()
        session.add(
            ListingSnapshot(
                listing_id=listing_id,
                run_id=run_id,
                status="listed",
                currency="TON",
                price=Decimal(1),
                observed_at=AT - timedelta(seconds=2),
                ingested_at=AT,
                provenance={"source_collection_id": "late-route", "mapping_evidence": "late-proof"},
            )
        )
    data = await load(sessions)
    assert View(data, "42", "TON", AT).current().floor.value == 80
    assert not next(q for q in data.quotes if q.listing_id == str(listing_id)).identity_verified
    async with sessions() as session:
        later = await analytics_data(session, "42", "TON", AT + timedelta(seconds=2))
    assert View(later, "42", "TON", AT + timedelta(seconds=2)).current().floor.value == 1


async def test_attribute_ingestion_clock_and_source_isolation(seeded):
    _, sessions, _, fixture = seeded
    q = target(fixture)
    async with sessions.begin() as session:
        session.add(
            GiftAttribute(
                gift_id=UUID(q.gift_id),
                source="portals",
                kind="model",
                name="Future",
                source_id="synthetic-future",
                observed_at=q.observed_at,
                ingested_at=AT + timedelta(seconds=1),
            )
        )
    data = await load(sessions)
    assert View(data, "42", "TON", AT).ask(q).attributes["model"].name == "Ruby"


async def test_capacity_refuses_silent_subset(seeded):
    with pytest.raises(AnalyticsCapacityError):
        await load(seeded[1], max_rows=1)


async def test_api_current_compare_history_comparables_opportunities_read_only(seeded):
    engine, sessions, cfg, fixture = seeded
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    params = {"collection_id": "42", "as_of": AT.isoformat()}
    async with sessions() as session:
        before = await session.scalar(select(func.count()).select_from(ListingSnapshot))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        paths = [
            "/analytics/current",
            "/analytics/compare",
            "/analytics/history",
            f"/analytics/listings/{target(fixture).listing_id}/comparables",
            "/analytics/opportunities",
            "/analytics/listings",
        ]
        for path in paths:
            response = await c.get(path, params=params)
            assert response.status_code == 200, (path, response.text)
            assert "synthetic-private" not in response.text
            assert "confidence" in response.text
            assert (await c.post(path, params=params)).status_code == 405
        current = (await c.get(paths[0], params=params)).json()
        assert current["floor"]["value"] == "80.000000000"
        assert current["market_complete"] is False
        assert current["unknown"]["sales_volume"]["value"] is None
        compare = (await c.get(paths[1], params=params)).json()
        assert compare["spreads"][0]["difference"]["value"] == "20.000000000"
        page = (await c.get("/analytics/listings", params={**params, "limit": 2})).json()
        next_page = (
            await c.get("/analytics/listings", params={**params, "limit": 2, "offset": 2})
        ).json()
        assert page["observed_count"] == 8 and page["truncated"]
        assert {a["listing_id"] for a in page["items"]}.isdisjoint(
            a["listing_id"] for a in next_page["items"]
        )
        stale = (
            await c.get(paths[0], params={**params, "as_of": (AT + timedelta(hours=1)).isoformat()})
        ).json()
        assert stale["floor"]["value"] is None
        absent = (await c.get(paths[0], params={**params, "collection_id": "99"})).json()
        assert all(s["status"] == "missing" for s in absent["sources"])
        assert absent["floor"]["value"] is None
    async with engine.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(ListingSnapshot)) == before


@pytest.mark.parametrize(
    "query",
    [
        {"as_of": "2026-10-10T12:00:00"},
        {"as_of": "2099-01-01T00:00:00Z"},
        {"currency": "USD"},
        {"stale_after_seconds": 0},
        {"max_source_skew_seconds": 0},
        {"collection_id": "invalid"},
        {"gift_id": "bad-id"},
    ],
)
async def test_api_rejects_invalid_queries(analytics_storage, query):
    _, sessions, cfg = analytics_storage
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.get("/analytics/current", params={"collection_id": "42", **query})
        assert response.status_code == 422


async def test_api_limits_not_found_and_safe_error(seeded):
    _, sessions, cfg, _ = seeded
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    params = {"collection_id": "42", "as_of": AT.isoformat()}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.get(f"/analytics/listings/{uuid4()}/comparables", params=params)
        assert response.status_code == 404
        for query in (
            {"limit": 1},
            {"start": (AT + timedelta(seconds=1)).isoformat()},
            {"window_seconds": 0},
            {"start": (AT - timedelta(days=32)).isoformat()},
        ):
            assert (
                await c.get("/analytics/history", params={**params, **query})
            ).status_code == 422
    cfg.analytics_max_rows = 1
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.get("/analytics/current", params=params)
        assert response.status_code == 503
        assert response.json() == {"detail": "analytics_capacity_exceeded"}


async def test_analytics_only_lifespan_starts_no_collectors(analytics_storage, monkeypatch):
    cfg = analytics_storage[2]

    def forbidden(*args):
        raise AssertionError("analytics-only app must not create a marketplace client")

    for source in ("TelegramAdapter", "PortalsAdapter", "TonnelAdapter"):
        monkeypatch.setattr(f"app.main.{source}", forbidden)
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            assert (
                await c.get("/analytics/current", params={"collection_id": "42"})
            ).status_code == 200


async def test_scheduler_singleton_lock_independent_sources_and_cancellation(
    analytics_storage,
    monkeypatch,
):
    engine, sessions, cfg = analytics_storage
    from types import SimpleNamespace

    async def collected(adapter, sessions, settings):
        return f"collected-{adapter.source}"

    monkeypatch.setattr("app.scheduler.collect_once", collected)
    portals, tonnel = SimpleNamespace(source="portals"), SimpleNamespace(source="tonnel")
    async with engine.begin() as guard:
        await guard.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEYS["portals"]}
        )
        assert await scheduled_once(portals, sessions, engine, cfg) == "already_running"
        assert await scheduled_once(tonnel, sessions, engine, cfg) == "collected-tonnel"
    assert await scheduled_once(portals, sessions, engine, cfg) == "collected-portals"


async def test_api_database_errors_and_timeout_do_not_expose_details(seeded, monkeypatch):
    _, sessions, cfg, _ = seeded
    app = FastAPI()
    app.include_router(router(sessions, cfg))

    async def failed(*args):
        raise RuntimeError("synthetic-secret-request-body")

    monkeypatch.setattr("app.analytics.api.analytics_data", failed)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.get("/analytics/current", params={"collection_id": "42"})
        assert response.status_code == 503
        assert response.json() == {"detail": "analytics_unavailable"}

    async def slow(*args):
        await asyncio.Event().wait()

    cfg.analytics_timeout_seconds = 0.01
    monkeypatch.setattr("app.analytics.api.analytics_data", slow)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.get("/analytics/current", params={"collection_id": "42"})
        assert response.status_code == 503
        assert response.json() == {"detail": "analytics_unavailable"}


async def test_scheduler_cancellation_releases_postgres_lock(analytics_storage, monkeypatch):
    from types import SimpleNamespace

    engine, sessions, cfg = analytics_storage
    portals = SimpleNamespace(source="portals")
    entered = asyncio.Event()

    async def hanging(*args):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("app.scheduler.collect_once", hanging)
    task = asyncio.create_task(scheduled_once(portals, sessions, engine, cfg))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async def collected(*args):
        return "collected-portals"

    monkeypatch.setattr("app.scheduler.collect_once", collected)
    assert await scheduled_once(portals, sessions, engine, cfg) == "collected-portals"
