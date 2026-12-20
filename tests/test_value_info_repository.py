# Imported integration fixtures are injected intentionally.
# ruff: noqa: F811
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.adapters.base import SourceUnavailable
from app.adapters.telegram import TelegramAdapter
from app.domain import OwnerGiftObservation, VerifiedValueTarget, utcnow
from app.models import (
    CollectionRow,
    Gift,
    GiftAlias,
    ListingSnapshot,
    Marketplace,
    ProviderReportedLastSaleRow,
    ProviderValueSnapshot,
    Sale,
    ValueInfoRun,
)
from app.value_info.api import router
from app.value_info.repository import persist_value_info, targets, values_as_of
from app.value_info.worker import LOCK_KEY, enrichment_once
from tests.test_repository import storage  # noqa: F401
from tests.test_value_info import configured, value

pytestmark = pytest.mark.integration


async def test_watcher_ownership_keeps_single_instance_without_open_transaction(storage):
    from app.value_info.worker import ownership

    engine, sessions, _ = storage
    async with ownership(engine) as acquired:
        assert acquired
        async with ownership(engine) as second:
            assert not second
        async with sessions() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT a.xact_start,a.state FROM pg_stat_activity a JOIN pg_locks l "
                        "ON l.pid=a.pid WHERE l.locktype='advisory' AND l.objid=:key AND l.granted "
                        "AND a.datname=current_database()"
                    ),
                    {"key": LOCK_KEY},
                )
            ).one()
            assert row.xact_start is None
            assert row.state == "idle"
    async with ownership(engine) as acquired_again:
        assert acquired_again


@pytest.fixture
async def value_storage(storage):
    engine, sessions, cfg = storage
    identities = []
    async with sessions.begin() as s:
        s.add(Marketplace(id="telegram", name="Telegram"))
        s.add(CollectionRow(id="42", name="Synthetic Gift"))
        await s.flush()
        for number in (1, 2):
            key, tg_id, slug = uuid4(), str(90 + number), f"SyntheticGift-{number}"
            s.add(
                Gift(
                    id=key,
                    canonical_key="telegram:slug:" + slug.lower(),
                    telegram_slug=slug,
                    telegram_gift_id=tg_id,
                    collection_id="42",
                    number=number,
                    collection_verified=True,
                )
            )
            await s.flush()
            s.add(GiftAlias(source="telegram", source_gift_id=tg_id, gift_id=key))
            identities.append(
                VerifiedValueTarget(
                    gift_id=key,
                    telegram_slug=slug,
                    telegram_gift_id=tg_id,
                    collection_id="42",
                    number=number,
                )
            )
        key = uuid4()
        s.add(
            ValueInfoRun(
                id=key,
                started_at=utcnow() - timedelta(days=1),
                heartbeat_at=utcnow() - timedelta(days=1),
                ended_at=utcnow() - timedelta(days=1),
                status="ok",
                attempted=0,
                saved=0,
                failed=0,
            )
        )
    return engine, sessions, cfg, identities, key


async def test_restart_dedup_and_reexpressed_fiat_quote_is_not_new_sale(value_storage):
    _, sessions, _, ids, run = value_storage
    original = value().model_copy(update={"observed_at": utcnow() - timedelta(hours=2)})
    revised = value(last_sale_price=2400, currency="EUR").model_copy(
        update={"observed_at": original.observed_at + timedelta(hours=1)}
    )
    async with sessions.begin() as s:
        assert await persist_value_info(s, ids[0], original, run)
    # Fresh session simulates restart, immutable snapshots preserve both quotations.
    async with sessions.begin() as s:
        assert not await persist_value_info(s, ids[0], original, run)
        assert await persist_value_info(s, ids[0], revised, run)
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ProviderReportedLastSaleRow)) == 1
        assert await s.scalar(select(func.count()).select_from(ProviderValueSnapshot)) == 2
        assert await s.scalar(select(func.count()).select_from(Sale)) == 0
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == 0
        first = await s.scalar(select(ProviderReportedLastSaleRow))
        assert first.currency == "USD" and first.price_minor == 2300
        data = await values_as_of(s, ids[0].gift_id, utcnow())
        assert data["estimates"][0]["reported_sale_quote_minor"] == 2400
        assert data["estimates"][0]["values"]["currency"] == "EUR"
        assert data["estimates"][0]["quality"]["reported_sale_quote_changed"]
        assert not data["complete_sales_history"]


async def test_append_only_provider_history(value_storage):
    _, sessions, _, ids, run = value_storage
    async with sessions.begin() as s:
        await persist_value_info(s, ids[0], value(), run)
    for table in ("provider_value_snapshots", "provider_reported_last_sales"):
        for command in (f"DELETE FROM {table}", f"UPDATE {table} SET source='other'"):
            with pytest.raises(DBAPIError):
                async with sessions.begin() as s:
                    await s.execute(text(command))


async def test_both_asof_clocks_and_event_time_does_not_backfill(value_storage):
    _, sessions, _, ids, run = value_storage
    observed, ingested = utcnow() - timedelta(hours=2), utcnow() - timedelta(hours=1)
    sample = value().model_copy(update={"observed_at": observed})
    async with sessions.begin() as s:
        await persist_value_info(s, ids[0], sample, run, ingested)
    async with sessions() as s:
        for cutoff in (observed - timedelta(seconds=1), ingested - timedelta(seconds=1)):
            hidden = await values_as_of(s, ids[0].gift_id, cutoff)
            assert not hidden["estimates"] and not hidden["provider_reported_last_sales"]
        visible = await values_as_of(s, ids[0].gift_id, ingested)
        assert len(visible["estimates"]) == len(visible["provider_reported_last_sales"]) == 1


async def test_missing_sale_unknown_fields_and_verified_identity_only(value_storage):
    _, sessions, _, ids, run = value_storage
    sample = value(last_sale_price=None, last_sale_date=None, floor_price=None, listed_count=None)
    async with sessions.begin() as s:
        assert await persist_value_info(s, ids[0], sample, run)
        s.add(
            Gift(
                id=uuid4(),
                canonical_key="source:unverified",
                collection_id="42",
                number=3,
                telegram_slug="SyntheticGift-3",
                telegram_gift_id="93",
                collection_verified=False,
            )
        )
    async with sessions() as s:
        assert len(await targets(s, 10)) == 2
        data = await values_as_of(s, ids[0].gift_id, utcnow())
        assert not data["provider_reported_last_sales"]
        assert data["estimates"][0]["values"]["floor_price_minor"] is None
        assert data["estimates"][0]["quality"]["missing_last_sale"]
    for bad_target, bad_value in (
        (ids[0].model_copy(update={"telegram_gift_id": "other"}), sample),
        (ids[1], sample),
    ):
        with pytest.raises(ValueError, match="unverified_provider_identity"):
            async with sessions.begin() as s:
                await persist_value_info(s, bad_target, bad_value, run)
    with pytest.raises(ValueError, match="invalid_provider_recording_clock"):
        async with sessions.begin() as s:
            await persist_value_info(
                s, ids[0], sample, run, sample.observed_at - timedelta(seconds=1)
            )


async def test_worker_partial_errors_isolated_restart_interval_and_single_instance(
    value_storage,
    monkeypatch,
):
    engine, sessions, _, _, _ = value_storage
    cfg = configured()
    adapter = TelegramAdapter(cfg)
    adapter.get_value_info = AsyncMock(
        side_effect=[SourceUnavailable("private server error"), value()]
    )
    # Target order is UUID based; generate the response for the requested verified slug.
    calls = 0

    async def provider(slug, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SourceUnavailable("private server error")
        return value().model_copy(update={"telegram_slug": slug})

    adapter.get_value_info = AsyncMock(side_effect=provider)

    async def owner(target, **kwargs):
        return OwnerGiftObservation(
            gift_id=target.gift_id,
            telegram_slug=target.telegram_slug,
            telegram_gift_id=target.telegram_gift_id,
            collection_id=target.collection_id,
            number=target.number,
            observed_at=utcnow(),
        )

    adapter.get_owner_observation = AsyncMock(side_effect=owner)
    monkeypatch.setattr("app.value_info.worker.asyncio.sleep", AsyncMock())
    async with engine.begin() as guard:
        await guard.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})
        assert await enrichment_once(adapter, sessions, engine, cfg) == "already_running"
        assert adapter.get_value_info.await_count == 0
    assert await enrichment_once(adapter, sessions, engine, cfg) == "partial"
    assert await enrichment_once(adapter, sessions, engine, cfg) == "not_due"
    async with sessions() as s:
        run = await s.scalar(select(ValueInfoRun).order_by(ValueInfoRun.started_at.desc()))
        assert run.attempted == 2 and run.saved == 1 and run.failed == 1
        assert run.error_code == "provider_read_unavailable"
        assert await s.scalar(select(func.count()).select_from(ProviderValueSnapshot)) == 1
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == 0
        from app.models import SystemEvent

        failure = await s.scalar(
            select(SystemEvent).where(SystemEvent.kind == "value_info_target_failure")
        )
        assert failure.details["owner_succeeded"] is True
        assert failure.details["value_succeeded"] is False
        assert failure.details["parser_stage"] == "pre_parser"
        assert failure.details["error_category"] == "provider_error"
        assert "private server error" not in str(failure.details)


async def test_interrupted_run_recovered_without_mutating_provider_history(value_storage):
    engine, sessions, _, _, _ = value_storage
    cfg = configured()
    async with sessions.begin() as s:
        s.add(
            ValueInfoRun(
                status="running",
                started_at=utcnow(),
                heartbeat_at=utcnow(),
                attempted=1,
                saved=0,
                failed=0,
            )
        )
    adapter = TelegramAdapter(cfg)
    adapter.get_value_info = AsyncMock()
    assert await enrichment_once(adapter, sessions, engine, cfg) == "not_due"
    adapter.get_value_info.assert_not_awaited()
    async with sessions() as s:
        run = await s.scalar(select(ValueInfoRun).order_by(ValueInfoRun.started_at.desc()))
        assert run.status == "interrupted" and run.error_code == "worker_interrupted"


async def test_read_api_get_only_no_mutation_and_asof(value_storage):
    _, sessions, cfg, ids, run = value_storage
    observed, ingested = utcnow() - timedelta(hours=2), utcnow() - timedelta(hours=1)
    async with sessions.begin() as s:
        await persist_value_info(
            s, ids[0], value().model_copy(update={"observed_at": observed}), run, ingested
        )
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    endpoint = "/value-info/gifts/" + str(ids[0].gift_id)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        result = await c.get(endpoint)
        assert result.status_code == 200 and len(result.json()["estimates"]) == 1
        assert not result.json()["complete_sales_history"]
        assert (await c.get(endpoint, params={"as_of": observed.isoformat()})).json()[
            "estimates"
        ] == []
        assert (
            await c.get(endpoint, params={"as_of": (utcnow() + timedelta(days=1)).isoformat()})
        ).status_code == 422
        assert (await c.post(endpoint)).status_code == 405
        assert (await c.get("/value-info/gifts/" + str(UUID(int=1)))).status_code == 404
        status = (await c.get("/value-info/status")).json()
        assert status["estimate_snapshots"] == status["distinct_latest_sale_claims"] == 1
        assert not status["provenance"]["complete_sales_history"]
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ProviderValueSnapshot)) == 1


async def test_conflicting_replay_rejected_without_orphan_claims(value_storage):
    _, sessions, _, ids, run = value_storage
    original = value()
    async with sessions.begin() as s:
        await persist_value_info(s, ids[0], original, run)
    changed_sale = original.last_sale.model_copy(
        update={
            "occurred_at": original.last_sale.occurred_at + timedelta(seconds=1),
        }
    )
    conflicting = original.model_copy(update={"last_sale": changed_sale})
    with pytest.raises(ValueError, match="provider_observation_identity_conflict"):
        async with sessions.begin() as s:
            await persist_value_info(s, ids[0], conflicting, run)
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ProviderReportedLastSaleRow)) == 1
        assert await s.scalar(select(func.count()).select_from(ProviderValueSnapshot)) == 1


async def test_concurrent_replay_is_idempotent(value_storage):
    _, sessions, _, ids, run = value_storage
    original = value()

    async def persist():
        async with sessions.begin() as s:
            return await persist_value_info(s, ids[0], original, run)

    assert sorted(await asyncio.gather(persist(), persist())) == [False, True]
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ProviderReportedLastSaleRow)) == 1


async def test_malformed_slug_does_not_poison_verified_target_selection(value_storage):
    _, sessions, _, _, _ = value_storage
    async with sessions.begin() as s:
        for number, slug in ((3, "private?malformed"), (4, "SyntheticGift-99")):
            key, tg_id = uuid4(), str(90 + number)
            s.add(
                Gift(
                    id=key,
                    canonical_key=f"synthetic:{number}",
                    collection_id="42",
                    number=number,
                    telegram_slug=slug,
                    telegram_gift_id=tg_id,
                    collection_verified=True,
                )
            )
            await s.flush()
            s.add(GiftAlias(source="telegram", source_gift_id=tg_id, gift_id=key))
    async with sessions() as s:
        selected = await targets(s, 100)
        assert len(selected) == 2
        assert all(t.telegram_slug in {"SyntheticGift-1", "SyntheticGift-2"} for t in selected)
