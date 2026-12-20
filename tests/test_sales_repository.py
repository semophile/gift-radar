"""PostgreSQL transaction truth views; exclusively a migrated *_test database."""

import os
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, func, inspect, select, text
from sqlalchemy.engine import make_url

from app.config import Settings
from app.db import database
from app.models import (
    Base,
    CollectionRow,
    CollectionSnapshot,
    CollectorRun,
    Gift,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    Marketplace,
    OfficialSaleEvidence,
    OwnerObservation,
    ProviderReportedLastSaleRow,
    ProviderValueSnapshot,
    ValueInfoRun,
)
from app.sales.api import load_data, router
from app.sales.lifecycle import reconstruct
from app.sales.research import from_sales_data
from tests.test_sales import AT

pytestmark = pytest.mark.integration


@pytest.fixture
async def sales_storage():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL must select a migrated PostgreSQL *_test database")
    if not make_url(url).database.endswith("_test"):
        pytest.fail("Refusing to clear a database without _test suffix")
    cfg = Settings(_env_file=None, database_url=url, collectors_enabled=False)
    engine, sessions = database(cfg)
    async with engine.begin() as connection:
        tables = await connection.run_sync(lambda c: inspect(c).get_table_names())
        assert "official_sale_evidence" in tables
        names = ", ".join(f'"{name}"' for name in Base.metadata.tables)
        await connection.execute(text(f"TRUNCATE TABLE {names} CASCADE"))
    gid, lid, baseline_id, value_id, owner_id = (uuid4() for _ in range(5))
    old_claim, new_claim, value_run = (uuid4() for _ in range(3))
    async with sessions.begin() as session:
        session.add(Marketplace(id="telegram", name="telegram"))
        session.add(CollectionRow(id="42", name="Synthetic"))
        await session.flush()
        session.add(
            Gift(
                id=gid,
                canonical_key="telegram:slug:synthetic-1",
                telegram_slug="Synthetic-1",
                telegram_gift_id="123",
                collection_id="42",
                number=1,
                collection_verified=True,
            )
        )
        session.add(ValueInfoRun(id=value_run, status="ok", started_at=AT, heartbeat_at=AT))
        await session.flush()
        session.add(
            Listing(
                id=lid,
                source="telegram",
                source_listing_id="123",
                gift_id=gid,
                collection_id="42",
                currency="TON",
                active=False,
                last_observed_at=AT + timedelta(days=2),
            )
        )
        session.add(
            ProviderReportedLastSaleRow(
                id=old_claim,
                gift_id=gid,
                source="telegram",
                occurred_at=AT - timedelta(days=1),
                observed_at=AT + timedelta(minutes=1),
                ingested_at=AT + timedelta(minutes=1),
                currency="USD",
                price_minor=1000,
                venue="not_fragment",
                evidence={},
            )
        )
        session.add(
            ProviderReportedLastSaleRow(
                id=new_claim,
                gift_id=gid,
                source="telegram",
                occurred_at=AT + timedelta(minutes=3),
                observed_at=AT + timedelta(minutes=6),
                ingested_at=AT + timedelta(minutes=7),
                currency="USD",
                price_minor=1100,
                venue="fragment",
                evidence={},
            )
        )
        await session.flush()
        for minute, status, price in (
            (0, "listed", "10"),
            (1, "listed", "10"),
            (2, "listed", "9"),
            (3, "missing_unconfirmed", None),
            (4, "listed", "9"),
            (5, "listed", "8"),
        ):
            run_id = uuid4()
            observed = AT + timedelta(minutes=minute)
            ingested = AT + timedelta(days=2) if minute == 5 else observed
            session.add(
                CollectorRun(
                    id=run_id,
                    source="telegram",
                    started_at=observed,
                    ended_at=ingested,
                    status="partial" if minute != 3 else "ok",
                )
            )
            await session.flush()
            session.add(
                CollectionSnapshot(
                    source="telegram",
                    collection_id="42",
                    run_id=run_id,
                    currency="TON",
                    complete=minute == 3,
                    observed_at=observed,
                    ingested_at=ingested,
                    metrics={},
                    quality={},
                )
            )
            session.add(
                ListingSnapshot(
                    listing_id=lid,
                    run_id=run_id,
                    status=status,
                    currency="TON",
                    price=Decimal(price) if price else None,
                    raw_price=Decimal(price) if price else None,
                    observed_at=observed,
                    ingested_at=ingested,
                    listing_url="https://t.me/nft/Synthetic-1" if status == "listed" else None,
                    seller="private-owner-must-not-appear",
                    provenance={},
                )
            )
            if status == "listed":
                session.add(
                    GiftAttribute(
                        gift_id=gid,
                        source="telegram",
                        kind="model",
                        source_id="m",
                        name="Synthetic Model",
                        rarity_permille=20,
                        observed_at=observed,
                        ingested_at=ingested,
                    )
                )
        session.add(
            ProviderValueSnapshot(
                id=baseline_id,
                gift_id=gid,
                run_id=value_run,
                source="telegram",
                currency="USD",
                observed_at=AT + timedelta(minutes=1),
                ingested_at=AT + timedelta(minutes=1),
                estimates={"telegram_slug": "Synthetic-1", "floor_price_minor": 500},
                reported_sale_id=old_claim,
                reported_sale_quote_minor=1000,
                quality={},
            )
        )
        session.add(
            ProviderValueSnapshot(
                id=value_id,
                gift_id=gid,
                run_id=value_run,
                source="telegram",
                currency="USD",
                observed_at=AT + timedelta(minutes=6),
                ingested_at=AT + timedelta(minutes=7),
                estimates={"telegram_slug": "Synthetic-1", "average_price_minor": 1200},
                reported_sale_id=new_claim,
                reported_sale_quote_minor=1100,
                quality={},
            )
        )
        session.add(
            OwnerObservation(
                id=owner_id,
                gift_id=gid,
                telegram_slug="Synthetic-1",
                telegram_gift_id="123",
                collection_id="42",
                number=1,
                owner_fingerprint="private-digest",
                owner_changed=True,
                attributes=[],
                native_asks=[],
                quality={},
                observed_at=AT + timedelta(minutes=2),
                ingested_at=AT + timedelta(minutes=2),
            )
        )
        await session.flush()
        session.add(
            OfficialSaleEvidence(
                gift_id=gid,
                event_at=AT + timedelta(minutes=3),
                observed_at=AT + timedelta(minutes=6),
                ingested_at=AT + timedelta(minutes=7),
                currency="USD",
                price_minor=1100,
                venue="fragment",
                baseline_snapshot_id=baseline_id,
                provider_snapshot_id=value_id,
                classification="CONFIRMED_OFFICIAL_SALE",
                native_execution_price=None,
                native_execution_currency=None,
                evidence={},
            )
        )
    yield engine, sessions, cfg
    await engine.dispose()


async def test_compressed_lifecycle_keeps_reprice_missing_relisting_and_rejects_late_ingestion(
    sales_storage,
):
    _, sessions, _ = sales_storage
    at = AT + timedelta(minutes=10)
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        dataset = await load_data(session, "42", "TON", at, 1000)
    lifecycle = reconstruct(dataset, at)[0]
    assert lifecycle.relisting_count == 1 and lifecycle.repricing_count == 1
    assert lifecycle.listing_price == 9
    # The unchanged first post-baseline 10 TON observation must survive compression.
    assert len(dataset.analytics.quotes) == 5
    assert len(dataset.analytics.attributes) == 1
    assert lifecycle.owner_change_count == 1 and len(lifecycle.confirmed_sale_ids) == 1
    assert "private-digest" not in lifecycle.model_dump_json()


async def test_all_sales_gets_are_readonly_private_safe_and_asof_correct(sales_storage):
    engine, sessions, cfg = sales_storage
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with sessions.begin() as session:
        before = {
            table: await session.scalar(select(func.count()).select_from(model))
            for table, model in (
                ("snapshots", ListingSnapshot),
                ("values", ProviderValueSnapshot),
                ("sales", OfficialSaleEvidence),
                ("owners", OwnerObservation),
            )
        }
    statements = []

    def statement_listener(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split()[0].upper())

    event.listen(engine.sync_engine, "before_cursor_execute", statement_listener)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        early = {"as_of": (AT + timedelta(minutes=6)).isoformat()}
        assert (await client.get("/sales/status", params=early)).json()[
            "confirmed_sales_count"
        ] == 0
        assert (await client.get("/sales/recent", params=early)).json()["items"] == []
        params = {
            "collection_id": "42",
            "currency": "TON",
            "as_of": (AT + timedelta(minutes=10)).isoformat(),
        }
        for path in (
            "status",
            "recent",
            "liquidity",
            "lifecycles",
            "executable-value",
            "model-status",
        ):
            response = await client.get(f"/sales/{path}", params=params)
            assert response.status_code == 200, path
            assert "private-owner" not in response.text and "private-digest" not in response.text
        result = (await client.get("/sales/status", params=params)).json()
        assert result["confirmed_sales_count"] == 1 and result["relisted_listings"] == 1
        assert result["confirmed_listing_executions"] == 0 and result["trading_enabled"] is False
        assert (await client.post("/sales/status")).status_code == 405
        assert (
            await client.get("/sales/liquidity", params={**params, "currency": "USD"})
        ).status_code == 422
    event.remove(engine.sync_engine, "before_cursor_execute", statement_listener)
    assert set(statements) <= {"SELECT", "SET"}
    async with sessions.begin() as session:
        after = {
            table: await session.scalar(select(func.count()).select_from(model))
            for table, model in (
                ("snapshots", ListingSnapshot),
                ("values", ProviderValueSnapshot),
                ("sales", OfficialSaleEvidence),
                ("owners", OwnerObservation),
            )
        }
    assert before == after


async def test_status_missing_from_partial_scan_is_not_confirmed_disappearance(sales_storage):
    _, sessions, cfg = sales_storage
    async with sessions.begin() as session:
        listing = await session.scalar(select(Listing))
        run = CollectorRun(
            source="telegram", status="partial", started_at=AT + timedelta(minutes=11)
        )
        session.add(run)
        await session.flush()
        session.add(
            ListingSnapshot(
                listing_id=listing.id,
                run_id=run.id,
                status="missing_unconfirmed",
                currency="TON",
                observed_at=AT + timedelta(minutes=11),
                ingested_at=AT + timedelta(minutes=11),
            )
        )
        session.add(
            CollectionSnapshot(
                source="telegram",
                collection_id="42",
                run_id=run.id,
                currency="TON",
                complete=False,
                metrics={},
                quality={},
                observed_at=AT + timedelta(minutes=11),
                ingested_at=AT + timedelta(minutes=11),
            )
        )
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = (
            await client.get(
                "/sales/status", params={"as_of": (AT + timedelta(minutes=12)).isoformat()}
            )
        ).json()
        assert result["ambiguous_delistings"] == 0


async def test_first_post_baseline_episode_is_frozen_as_cutoff_advances(sales_storage):
    _, sessions, _ = sales_storage
    async with sessions.begin() as session:
        early = await load_data(session, "42", "TON", AT + timedelta(minutes=4), 1000)
        later = await load_data(session, "42", "TON", AT + timedelta(minutes=10), 1000)
    first = from_sales_data(early, AT + timedelta(minutes=4)).episodes[0]
    advanced = from_sales_data(later, AT + timedelta(minutes=10)).episodes[0]
    assert first.as_of == AT + timedelta(minutes=1)
    assert first == advanced


async def test_late_baseline_never_leaks_and_stable_asks_cannot_keep_episode_immature(
    sales_storage,
):
    _, sessions, _ = sales_storage
    gid, lid, baseline_id = uuid4(), uuid4(), uuid4()
    async with sessions.begin() as session:
        value_run = await session.scalar(select(ValueInfoRun.id).limit(1))
        session.add(
            Gift(
                id=gid,
                canonical_key="telegram:slug:late-2",
                telegram_slug="Late-2",
                telegram_gift_id="456",
                collection_id="42",
                number=2,
                collection_verified=True,
            )
        )
        await session.flush()
        session.add(
            Listing(
                id=lid,
                source="telegram",
                source_listing_id="456",
                gift_id=gid,
                collection_id="42",
                currency="TON",
                active=True,
                last_observed_at=AT,
            )
        )
        session.add(
            ProviderValueSnapshot(
                id=baseline_id,
                gift_id=gid,
                run_id=value_run,
                source="telegram",
                currency="USD",
                observed_at=AT + timedelta(minutes=1),
                ingested_at=AT + timedelta(minutes=20),
                estimates={"telegram_slug": "Late-2"},
                reported_sale_id=None,
                reported_sale_quote_minor=None,
                quality={},
            )
        )
        session.add(
            GiftAttribute(
                gift_id=gid,
                source="telegram",
                kind="model",
                source_id="late",
                name="Late Model",
                rarity_permille=5,
                observed_at=AT,
                ingested_at=AT,
            )
        )
        await session.flush()
        for minute in (0, 1, 2, 21, 22):
            observed = AT + timedelta(minutes=minute)
            run_id = await session.scalar(
                select(CollectorRun.id)
                .where(
                    CollectorRun.source == "telegram",
                    CollectorRun.started_at == observed,
                )
                .limit(1)
            )
            if run_id is None:
                run_id = uuid4()
                session.add(
                    CollectorRun(
                        id=run_id,
                        source="telegram",
                        status="partial",
                        started_at=observed,
                        ended_at=observed,
                    )
                )
                await session.flush()
                session.add(
                    CollectionSnapshot(
                        source="telegram",
                        collection_id="42",
                        currency="TON",
                        run_id=run_id,
                        complete=False,
                        metrics={},
                        quality={},
                        observed_at=observed,
                        ingested_at=observed,
                    )
                )
            session.add(
                ListingSnapshot(
                    listing_id=lid,
                    run_id=run_id,
                    status="listed",
                    currency="TON",
                    price=Decimal("10"),
                    raw_price=Decimal("10"),
                    observed_at=observed,
                    ingested_at=observed,
                    listing_url="https://t.me/nft/Late-2",
                    provenance={},
                )
            )
    async with sessions.begin() as session:
        early = await load_data(session, "42", "TON", AT + timedelta(minutes=19), 1000)
        matured = await load_data(session, "42", "TON", AT + timedelta(minutes=25), 1000)
    assert not any(v.gift_id == str(gid) for v in early.values)
    assert not any(
        e.gift_id == str(gid)
        for e in from_sales_data(
            early,
            AT + timedelta(minutes=19),
        ).episodes
    )
    before = next(
        e
        for e in from_sales_data(matured, AT + timedelta(minutes=25)).episodes
        if e.gift_id == str(gid)
    )
    assert before.as_of == AT + timedelta(minutes=21)
    assert before.baseline_snapshot_id == str(baseline_id)
    async with sessions.begin() as session:
        for minute in (26, 27):
            observed = AT + timedelta(minutes=minute)
            run_id = uuid4()
            session.add(
                CollectorRun(
                    id=run_id,
                    source="telegram",
                    status="partial",
                    started_at=observed,
                    ended_at=observed,
                )
            )
            await session.flush()
            session.add(
                CollectionSnapshot(
                    source="telegram",
                    collection_id="42",
                    currency="TON",
                    run_id=run_id,
                    complete=False,
                    metrics={},
                    quality={},
                    observed_at=observed,
                    ingested_at=observed,
                )
            )
            session.add(
                ListingSnapshot(
                    listing_id=lid,
                    run_id=run_id,
                    status="listed",
                    currency="TON",
                    price=Decimal("10"),
                    raw_price=Decimal("10"),
                    observed_at=observed,
                    ingested_at=observed,
                    listing_url="https://t.me/nft/Late-2",
                    provenance={},
                )
            )
    async with sessions.begin() as session:
        advanced = await load_data(session, "42", "TON", AT + timedelta(minutes=30), 1000)
    after = next(
        e
        for e in from_sales_data(advanced, AT + timedelta(minutes=30)).episodes
        if e.gift_id == str(gid)
    )
    assert before == after  # Same frozen identity, baseline, features and prediction clock.
    assert any(
        q.gift_id == str(gid) and q.observed_at == AT + timedelta(minutes=21)
        for q in advanced.analytics.quotes
    )
