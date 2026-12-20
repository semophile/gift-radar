"""Real PostgreSQL integration tests. No SQLite substitute for transaction semantics."""

import asyncio
import os
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.adapters.base import MarketAdapter
from app.collector import collect_once
from app.config import MarketScope, Settings
from app.db import database
from app.domain import Collection, GiftIdentity, ListingBatch, ListingObservation, utcnow
from app.main import create_app
from app.models import (
    Base,
    CollectionAlias,
    CollectionSnapshot,
    CollectorRun,
    Gift,
    GiftAlias,
    Listing,
    ListingSnapshot,
    Sale,
    SystemEvent,
)
from app.repository import listings_as_of, persist_batch, put_catalogue, put_collection_mappings

pytestmark = pytest.mark.integration


@pytest.fixture
async def storage():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a migrated dedicated PostgreSQL *_test database")
    parsed = make_url(url)
    if not parsed.database or not parsed.database.endswith("_test"):
        pytest.fail("Refusing to clear a database without _test suffix")
    settings = Settings(
        _env_file=None, database_url=url, telegram_enabled=False, collect_interval_seconds=3600
    )
    engine, sessions = database(settings)
    async with engine.begin() as conn:
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert "alembic_version" in tables, "Apply migrations before running integration tests"
        names = ", ".join(f'"{name}"' for name in Base.metadata.tables)
        await conn.execute(text(f"TRUNCATE TABLE {names} CASCADE"))
    yield engine, sessions, settings
    await engine.dispose()


def batch(at, price="112", *, source="telegram", complete=True, empty=False):
    items = (
        ()
        if empty
        else (
            ListingObservation(
                identity=GiftIdentity(
                    source=source,
                    source_gift_id=f"{source}-99",
                    gift_id="99",
                    telegram_slug="Synthetic-1",
                    collection_id="42",
                    collection="Synthetic",
                    number=1,
                ),
                source_listing_id=f"{source}-listing",
                currency="TON",
                raw_price=Decimal(price) * 10**9,
                price=Decimal(price),
                price_ton=Decimal(price),
                observed_at=at,
            ),
        )
    )
    return ListingBatch(
        source=source, collection_id="42", observed_at=at, listings=items, complete=complete
    )


async def save(sessions, value):
    async with sessions.begin() as session:
        run = CollectorRun(source=value.source)
        session.add(run)
        await session.flush()
        return await persist_batch(session, value, run.id)


async def count(sessions, model):
    async with sessions() as session:
        return await session.scalar(select(func.count()).select_from(model))


async def test_schema_matches_migrations(storage):
    engine, _, _ = storage
    async with engine.connect() as conn:
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert set(Base.metadata.tables) <= set(tables)
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        expected_head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == expected_head
        assert await conn.scalar(
            text(
                "SELECT indisvalid FROM pg_index "
                "WHERE indexrelid=to_regclass('ix_listing_currency_latest')"
            )
        )
        assert (
            await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid "
                    "WHERE i.indisvalid AND c.relname IN "
                    "('ix_identity_subject_latest','ix_listing_missing_asof','ix_listing_growth_clock')"
                )
            )
            == 3
        )


async def test_ordered_source_clocks_preserve_late_observations_and_as_of(storage):
    from app.repository import collector_status

    _, sessions, cfg = storage
    base = utcnow() - timedelta(minutes=5)
    await save(sessions, batch(base + timedelta(minutes=1), "101"))
    await save(sessions, batch(base, "100"))
    async with sessions() as session:
        snapshots = (
            await session.scalars(select(ListingSnapshot).order_by(ListingSnapshot.ingested_at))
        ).all()
        early = await collector_status(session, cfg, snapshots[0].ingested_at)
        later = await collector_status(session, cfg, utcnow())
        assert early["telegram"]["last_data_ingested_at"] == snapshots[0].ingested_at
        assert later["telegram"]["last_data_ingested_at"] == snapshots[1].ingested_at
        assert (
            early["telegram"]["last_data_observed_at"]
            == later["telegram"]["last_data_observed_at"]
            == base + timedelta(minutes=1)
        )
        assert later["getgems"]["last_data_observed_at"] is None


async def test_duplicate_listing_and_replay_are_idempotent(storage):
    _, sessions, _ = storage
    value = batch(utcnow())
    doubled = value.model_copy(update={"listings": value.listings * 2})
    result = await save(sessions, doubled)
    assert result == {"seen": 2, "created": 1, "updated": 1}
    result = await save(sessions, value)
    assert result == {"seen": 1, "created": 0, "updated": 0}
    assert await count(sessions, ListingSnapshot) == 1
    assert await count(sessions, CollectionSnapshot) == 1


async def test_price_changes_and_disappearance_preserve_history(storage):
    _, sessions, _ = storage
    at = utcnow() - timedelta(hours=1)
    for minutes, price in [(0, "112"), (4, "109"), (17, "102")]:
        await save(sessions, batch(at + timedelta(minutes=minutes), price))
    await save(sessions, batch(at + timedelta(minutes=25), empty=True))
    async with sessions() as session:
        rows = list(
            (
                await session.scalars(select(ListingSnapshot).order_by(ListingSnapshot.observed_at))
            ).all()
        )
        assert [r.price for r in rows] == [Decimal(112), Decimal(109), Decimal(102), None]
        assert rows[-1].status == "missing_unconfirmed"
        assert not (await session.scalar(select(Listing))).active
    assert await count(sessions, Sale) == 0


async def test_partial_scan_does_not_close_listings(storage):
    _, sessions, _ = storage
    at = utcnow()
    await save(sessions, batch(at))
    await save(sessions, batch(at + timedelta(seconds=1), complete=False, empty=True))
    async with sessions() as session:
        assert (await session.scalar(select(Listing))).active
    assert await count(sessions, ListingSnapshot) == 1


async def test_same_gift_across_markets(storage):
    _, sessions, _ = storage
    at = utcnow()
    await save(sessions, batch(at))
    await save(sessions, batch(at, source="portals_fixture"))
    assert await count(sessions, Gift) == 1
    assert await count(sessions, GiftAlias) == 2
    assert await count(sessions, Listing) == 2


async def test_out_of_order_does_not_reactivate_missing(storage):
    _, sessions, _ = storage
    at = utcnow() - timedelta(hours=1)
    await save(sessions, batch(at))
    await save(sessions, batch(at + timedelta(minutes=25), empty=True))
    await save(sessions, batch(at + timedelta(minutes=4), "109"))
    async with sessions() as session:
        listing = await session.scalar(select(Listing))
        assert not listing.active
        assert listing.last_observed_at == at + timedelta(minutes=25)
    assert await count(sessions, ListingSnapshot) == 3


async def test_conflicting_replay_rejected_atomically(storage):
    _, sessions, _ = storage
    at = utcnow()
    await save(sessions, batch(at))
    with pytest.raises(ValueError, match="Conflicting historical"):
        await save(sessions, batch(at, "1"))
    assert await count(sessions, ListingSnapshot) == 1


async def test_as_of_excludes_future_and_late_ingested_data(storage):
    _, sessions, _ = storage
    before_ingestion = utcnow()
    await save(sessions, batch(before_ingestion - timedelta(days=1)))
    async with sessions() as session:
        assert await listings_as_of(session, before_ingestion) == []
        rows = await listings_as_of(session, utcnow())
        assert len(rows) == 1 and rows[0].price == Decimal(112)
    await save(sessions, batch(utcnow() + timedelta(days=1), "999"))
    async with sessions() as session:
        rows = await listings_as_of(session, utcnow())
        assert len(rows) == 1 and rows[0].price == Decimal(112)


async def test_history_cannot_be_updated_or_deleted(storage):
    _, sessions, _ = storage
    await save(sessions, batch(utcnow()))
    for statement in ("UPDATE listing_snapshots SET price=1", "DELETE FROM listing_snapshots"):
        with pytest.raises(DBAPIError, match="append-only"):
            async with sessions.begin() as session:
                await session.execute(text(statement))
    assert await count(sessions, ListingSnapshot) == 1


async def test_late_new_identity_respects_existing_complete_scan(storage):
    _, sessions, _ = storage
    at = utcnow() - timedelta(hours=1)
    await save(sessions, batch(at + timedelta(minutes=25), empty=True))
    await save(sessions, batch(at))
    async with sessions() as session:
        assert not (await session.scalar(select(Listing))).active
        rows = await listings_as_of(session, utcnow())
        assert len(rows) == 1 and rows[0].status == "missing_unconfirmed"


async def test_verified_collection_number_merges_native_market_ids(storage):
    _, sessions, _ = storage
    at = utcnow()
    official = batch(at)
    await save(sessions, official)
    item = official.listings[0]
    for source, native_id in (("portals", "provider-uuid"), ("tonnel", "987654")):
        identity = item.identity.model_copy(
            update={
                "source": source,
                "source_gift_id": native_id,
                "gift_id": None,
                "telegram_slug": None,
                "collection_verified": True,
            }
        )
        await save(
            sessions,
            ListingBatch(
                source=source,
                collection_id="42",
                observed_at=at,
                listings=(
                    item.model_copy(
                        update={
                            "identity": identity,
                            "source_listing_id": native_id,
                            "provenance": {"fees": "unknown"},
                        }
                    ),
                ),
                quality={"error_code": "coverage_unverified"},
            ),
        )
    assert await count(sessions, Gift) == 1
    assert await count(sessions, GiftAlias) == 3
    assert await count(sessions, Listing) == 3
    async with sessions() as session:
        snapshots = list(
            (
                await session.scalars(
                    select(CollectionSnapshot).where(CollectionSnapshot.source != "telegram")
                )
            ).all()
        )
        assert all(row.quality["error_code"] == "coverage_unverified" for row in snapshots)
        records = [
            row for row in (await session.scalars(select(ListingSnapshot))).all() if row.provenance
        ]
        assert len(records) == 2 and all(row.provenance["fees"] == "unknown" for row in records)


async def test_unverified_names_and_numbers_never_merge(storage):
    _, sessions, _ = storage
    at = utcnow()
    for source in ("portals", "tonnel"):
        value = batch(at, source=source)
        item = value.listings[0]
        identity = item.identity.model_copy(update={"gift_id": None, "telegram_slug": None})
        await save(
            sessions,
            value.model_copy(
                update={
                    "listings": (item.model_copy(update={"identity": identity}),),
                }
            ),
        )
    assert await count(sessions, Gift) == 2


async def test_collection_mapping_remap_rejected(storage):
    _, sessions, _ = storage
    scope = MarketScope(
        collection_id="42",
        source_collection_id="native-id",
        name="Synthetic",
        mapping_evidence="synthetic fixture mapping",
    )
    async with sessions.begin() as session:
        await put_catalogue(
            session,
            "portals",
            [Collection(id="42", name="Synthetic"), Collection(id="43", name="Other")],
        )
        await put_collection_mappings(session, "portals", [scope])
    with pytest.raises(ValueError, match="mapping conflict"):
        async with sessions.begin() as session:
            await put_collection_mappings(
                session,
                "portals",
                [
                    scope.model_copy(
                        update={
                            "collection_id": "43",
                        }
                    )
                ],
            )
    assert await count(sessions, CollectionAlias) == 1


async def test_http_collector_end_to_end_is_partial_without_leaking_auth(storage):
    from app.adapters.portals import PortalsAdapter

    _, sessions, cfg = storage
    cfg.portals_enabled = True
    from pydantic import SecretStr

    cfg.portals_auth_token = SecretStr("tma synthetic-never-store-this")
    # Use a compact explicit synthetic response to isolate persistence from fixture variants.
    cfg.portals_collections = [
        MarketScope(
            collection_id="42",
            source_collection_id="fixture-uuid",
            name="Synthetic",
            mapping_evidence="fixture evidence",
        )
    ]
    response = {
        "results": [
            {
                "id": "native-nft",
                "collection_id": "fixture-uuid",
                "external_collection_number": 1,
                "price": "112",
                "status": "listed",
                "attributes": [],
            }
        ]
    }
    adapter = PortalsAdapter(cfg, httpx.MockTransport(lambda _: httpx.Response(200, json=response)))
    try:
        assert await collect_once(adapter, sessions, cfg) == "partial"
    finally:
        await adapter.close()
    assert await count(sessions, CollectionAlias) == 1
    assert await count(sessions, ListingSnapshot) == 1
    async with sessions() as session:
        record = await session.scalar(select(ListingSnapshot))
        assert "synthetic-never-store-this" not in str(record.provenance)
        run = await session.scalar(select(CollectorRun))
        assert run.error_code == "coverage_unverified"
        assert run.records_created == 1


class StubAdapter(MarketAdapter):
    source = "telegram"

    def __init__(self, state="ok", fail=False):
        self.state, self.fail = state, fail

    async def healthcheck(self):
        return self.state

    async def get_collections(self):
        return [Collection(id="42", name="Synthetic")]

    async def get_listings(self, collection_id):
        if self.fail:
            raise TimeoutError("private_token_should_never_be_stored")
        return batch(utcnow())


@pytest.mark.parametrize("state", ["disabled", "unavailable"])
async def test_unavailable_run_is_recorded(storage, state):
    _, sessions, cfg = storage
    assert await collect_once(StubAdapter(state), sessions, cfg) == state
    async with sessions() as session:
        run = await session.scalar(select(CollectorRun))
        assert run.status == state and run.ended_at is not None
        assert run.records_seen == 0 and run.latency_ms >= 0


async def test_failure_isolated_and_following_run_succeeds(storage):
    _, sessions, cfg = storage
    cfg.telegram_collection_ids = [42]
    assert await collect_once(StubAdapter(fail=True), sessions, cfg) == "failed"
    assert await collect_once(StubAdapter(), sessions, cfg) == "success"
    async with sessions() as session:
        event = await session.scalar(select(SystemEvent))
        assert event.details == {
            "code": "TimeoutError",
            "stage": "read_listings",
            "collection_id": "42",
        }
        runs = list(
            (await session.scalars(select(CollectorRun).order_by(CollectorRun.started_at))).all()
        )
        assert runs[-1].records_seen == 1 and runs[-1].records_created == 1
    assert await count(sessions, ListingSnapshot) == 1


async def test_telegram_identity_conflict_is_quarantined_without_aborting_run(storage):
    _, sessions, cfg = storage
    cfg.telegram_collection_ids = [42, 43]
    at = utcnow() - timedelta(minutes=1)
    original = batch(at)
    await save(sessions, original)
    conflicting = original.listings[0].model_copy(
        update={
            "identity": original.listings[0].identity.model_copy(
                update={"source_gift_id": "telegram-100", "gift_id": "100"}
            ),
            "observed_at": utcnow(),
        }
    )
    xtr = conflicting.model_copy(
        update={"currency": "XTR", "price_ton": None, "source_listing_id": "telegram-listing-XTR"}
    )
    valid = conflicting.model_copy(
        update={
            "identity": conflicting.identity.model_copy(
                update={
                    "source_gift_id": "telegram-101",
                    "gift_id": "101",
                    "telegram_slug": "Synthetic-2",
                    "number": 2,
                }
            ),
            "source_listing_id": "telegram-listing-2",
        }
    )
    following = valid.model_copy(
        update={
            "identity": valid.identity.model_copy(
                update={
                    "source_gift_id": "telegram-102",
                    "gift_id": "102",
                    "telegram_slug": "Following-1",
                    "collection_id": "43",
                    "number": 1,
                }
            ),
            "source_listing_id": "telegram-listing-3",
        }
    )

    class ConflictAdapter(StubAdapter):
        async def get_listings(self, collection_id):
            return ListingBatch(
                source="telegram",
                collection_id=collection_id,
                observed_at=utcnow(),
                listings=(valid, conflicting, xtr) if collection_id == "42" else (following,),
                complete=True,
            )

    assert await collect_once(ConflictAdapter(), sessions, cfg) == "partial"
    async with sessions() as session:
        gift = await session.scalar(select(Gift).where(Gift.telegram_slug == "synthetic-1"))
        assert gift.telegram_gift_id == "99"
        assert (
            await session.scalar(
                select(GiftAlias).where(GiftAlias.source_gift_id == "telegram-100")
            )
            is None
        )
        event = await session.scalar(
            select(SystemEvent).where(SystemEvent.kind == "collector_identity_rejection")
        )
        assert event.details["rejected_observations"] == 2
        assert event.details["stored_native_id"] == "99"
        assert event.details["observed_native_id"] == "100"
        assert event.details["slug_matches"] is True
        run = await session.scalar(select(CollectorRun).order_by(CollectorRun.started_at.desc()))
        assert run.status == "partial" and run.records_seen == 2
        assert run.error_code == "telegram_identity_conflict"
        scan = await session.scalar(
            select(CollectionSnapshot).where(
                CollectionSnapshot.run_id == run.id, CollectionSnapshot.collection_id == "42"
            )
        )
        assert scan.complete is False
        assert scan.quality["rejected_identity_observations"] == 2
        old_listing = await session.scalar(
            select(Listing).where(Listing.source_listing_id == "telegram-listing")
        )
        assert old_listing.active is True
    assert await count(sessions, ListingSnapshot) == 3
    assert await count(sessions, Gift) == 3
    assert await count(sessions, Sale) == 0


async def test_failed_portals_does_not_block_concurrent_tonnel_ingestion(storage):
    from pydantic import SecretStr

    from app.adapters.portals import PortalsAdapter
    from app.adapters.tonnel import TonnelAdapter

    _, sessions, cfg = storage
    cfg.portals_enabled = cfg.tonnel_enabled = True
    cfg.portals_auth_token = SecretStr("tma synthetic-portals-token")
    cfg.tonnel_auth_data = SecretStr("synthetic-tonnel-token")
    cfg.request_interval_seconds = 0
    cfg.max_retries = 0
    cfg.portals_collections = [
        MarketScope(
            collection_id="42",
            source_collection_id="synthetic-portals-collection",
            name="Synthetic Portals",
            mapping_evidence="synthetic fixture evidence",
        )
    ]
    cfg.tonnel_collections = [
        MarketScope(
            collection_id="43",
            source_collection_id="synthetic-tonnel-collection",
            name="Synthetic Tonnel",
            mapping_evidence="synthetic fixture evidence",
        )
    ]
    portals_started = asyncio.Event()
    release_portals = asyncio.Event()

    async def portals_response(request):
        assert request.method == "GET" and request.url.path == PortalsAdapter.endpoint
        portals_started.set()
        await release_portals.wait()
        raise RuntimeError("private_token_should_never_be_stored")

    async def tonnel_response(request):
        assert request.method == "POST" and request.url.path == TonnelAdapter.endpoint
        return httpx.Response(
            200,
            json=[
                {
                    "name": "Synthetic Tonnel",
                    "gift_id": 987654,
                    "gift_num": 1,
                    "price": "112.125",
                    "asset": "TON",
                    "status": "forsale",
                }
            ],
        )

    portals = PortalsAdapter(cfg, httpx.MockTransport(portals_response))
    tonnel = TonnelAdapter(cfg, httpx.MockTransport(tonnel_response))
    tasks = [asyncio.create_task(collect_once(portals, sessions, cfg))]
    try:
        async with asyncio.timeout(10):
            await portals_started.wait()
            tasks.append(asyncio.create_task(collect_once(tonnel, sessions, cfg)))
            assert await tasks[1] == "partial"
        assert not tasks[0].done()
        async with sessions() as session:
            runs = {row.source: row for row in (await session.scalars(select(CollectorRun))).all()}
            assert runs["portals"].status == "running"
            assert runs["tonnel"].status == "partial" and runs["tonnel"].records_created == 1
            listing = await session.scalar(select(Listing))
            snapshot = await session.scalar(select(ListingSnapshot))
            assert listing.source == "tonnel" and snapshot.run_id == runs["tonnel"].id
            assert snapshot.price == Decimal("112.125") and snapshot.currency == "TON"
        release_portals.set()
        async with asyncio.timeout(10):
            assert await tasks[0] == "failed"
        async with sessions() as session:
            runs = {row.source: row for row in (await session.scalars(select(CollectorRun))).all()}
            assert runs["portals"].error_code == "RuntimeError"
            assert runs["portals"].records_created == 0 and runs["portals"].ended_at is not None
            assert runs["tonnel"].records_created == 1
            event = await session.scalar(select(SystemEvent).where(SystemEvent.source == "portals"))
            assert event.details == {
                "code": "RuntimeError",
                "stage": "read_listings",
                "collection_id": "42",
            }
        assert await count(sessions, ListingSnapshot) == 1
        assert await count(sessions, Sale) == 0
    finally:
        release_portals.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await portals.close()
        await tonnel.close()


async def test_fastapi_lifespan_health_and_redis(storage):
    from redis.asyncio import Redis
    from redis.exceptions import RedisError

    _, _, cfg = storage
    redis = Redis.from_url(
        cfg.redis_url.get_secret_value(), socket_connect_timeout=1, socket_timeout=1
    )
    try:
        await redis.ping()
    except RedisError:
        pytest.skip("Redis service is unavailable; PostgreSQL-only lifecycle is tested separately")
    finally:
        await redis.aclose()
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for path in ("/health", "/health/db", "/health/redis"):
                response = await client.get(path)
                assert response.status_code == 200 and response.json()["status"] == "ok"
            for _ in range(50):
                response = await client.get("/health/collectors")
                if response.json().get("telegram", {}).get("status") == "disabled":
                    break
                await asyncio.sleep(0.02)
            assert response.json()["telegram"]["status"] == "disabled"


async def test_all_collectors_and_database_health_without_redis(storage):
    from pydantic import SecretStr

    _, _, cfg = storage
    cfg.redis_url = SecretStr("redis://127.0.0.1:1/0")
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for path in ("/health", "/health/db"):
                assert (await client.get(path)).status_code == 200
            assert (await client.get("/health/redis")).status_code == 503
            cfg.redis_enabled = False
            disabled = await client.get("/health/redis")
            assert disabled.status_code == 200
            assert disabled.json() == {
                "status": "disabled",
                "required": False,
                "persistence": "postgresql",
            }
            for _ in range(100):
                response = (await client.get("/health/collectors")).json()
                if all(
                    response.get(name, {}).get("status") == "disabled"
                    for name in ("telegram", "portals", "tonnel")
                ):
                    break
                await asyncio.sleep(0.02)
            assert set(response) == {"telegram", "portals", "tonnel"}
            assert all(item["status"] == "disabled" for item in response.values())
