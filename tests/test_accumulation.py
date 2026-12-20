"""Restart and source isolation under real PostgreSQL locks; no network clients."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.config import MarketScope
from app.domain import Collection, utcnow
from app.models import CollectionRow, CollectorRun, CollectorState, SystemEvent
from app.repository import (
    collector_status,
    heartbeat,
    persist_cooldown,
    put_catalogue,
    put_collection_mappings,
    source_cooldown_until,
    verified_settings,
)
from app.scheduler import LOCK_KEYS, scheduled_once
from tests.test_analytics_repository import analytics_storage  # noqa: F401

pytestmark = pytest.mark.integration


async def test_restart_durable_interval_and_owner_fencing(analytics_storage, monkeypatch):  # noqa: F811
    engine, sessions, cfg = analytics_storage
    now = utcnow()
    owner, newer = uuid4(), uuid4()
    async with sessions.begin() as s:
        s.add(
            CollectorRun(
                source="portals",
                status="partial",
                started_at=now - timedelta(seconds=10),
                ended_at=now,
            )
        )
        await heartbeat(s, "portals", owner, "waiting", 300, claim=True)

    async def forbidden(*args):
        raise AssertionError("Restart cannot duplicate a not-due scan")

    monkeypatch.setattr("app.scheduler.collect_once", forbidden)
    adapter = SimpleNamespace(source="portals", cooldown_remaining_seconds=0)
    assert await scheduled_once(adapter, sessions, engine, cfg, newer, True) == "not_due"
    async with sessions.begin() as s:
        await heartbeat(s, "portals", owner, "stopped", 300)
    async with sessions() as s:
        state = await s.get(CollectorState, "portals")
        assert state.owner_id == newer and state.state == "waiting"
        assert await s.scalar(select(func.count()).select_from(CollectorRun)) == 1


async def test_only_lock_owner_recovers_orphan_and_other_source_runs(
    analytics_storage,  # noqa: F811
    monkeypatch,
):
    engine, sessions, cfg = analytics_storage
    orphan, other = uuid4(), uuid4()
    async with sessions.begin() as s:
        s.add_all(
            [CollectorRun(id=orphan, source="portals"), CollectorRun(id=other, source="telegram")]
        )

    async def collected(adapter, *args):
        return "partial"

    monkeypatch.setattr("app.scheduler.collect_once", collected)
    async with engine.begin() as guard:
        await guard.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEYS["portals"]}
        )
        assert (
            await scheduled_once(SimpleNamespace(source="portals"), sessions, engine, cfg)
            == "already_running"
        )
        assert (
            await scheduled_once(SimpleNamespace(source="tonnel"), sessions, engine, cfg)
            == "partial"
        )
        async with sessions() as s:
            assert (await s.get(CollectorRun, orphan)).status == "running"
    assert (
        await scheduled_once(
            SimpleNamespace(source="portals"), sessions, engine, cfg, uuid4(), True
        )
        == "partial"
    )
    async with sessions() as s:
        recovered = await s.get(CollectorRun, orphan)
        assert recovered.status == "failed" and recovered.error_code == "collector_interrupted"
        assert (await s.get(CollectorRun, other)).status == "running"
        assert (
            await s.scalar(
                select(func.count())
                .select_from(SystemEvent)
                .where(SystemEvent.kind == "collector_recovered")
            )
            == 1
        )


async def test_rate_limit_survives_restart_without_blocking_another_source(
    analytics_storage,  # noqa: F811
    monkeypatch,
):
    engine, sessions, cfg = analytics_storage

    async def limited(adapter, *args):
        return "unavailable"

    monkeypatch.setattr("app.scheduler.collect_once", limited)
    limited_adapter = SimpleNamespace(source="portals", cooldown_remaining_seconds=3600)
    assert await scheduled_once(limited_adapter, sessions, engine, cfg) == "unavailable"

    async def forbidden(*args):
        raise AssertionError("Restart must respect durable cooldown")

    monkeypatch.setattr("app.scheduler.collect_once", forbidden)
    assert (
        await scheduled_once(
            SimpleNamespace(source="portals"), sessions, engine, cfg, uuid4(), True
        )
        == "cooldown"
    )
    monkeypatch.setattr("app.scheduler.collect_once", limited)
    assert (
        await scheduled_once(SimpleNamespace(source="tonnel"), sessions, engine, cfg)
        == "unavailable"
    )
    async with sessions.begin() as s:
        await persist_cooldown(s, "tonnel", 0)


async def test_cooldown_and_stopped_health_have_no_future_liveness_claim(analytics_storage):  # noqa: F811
    _, sessions, cfg = analytics_storage
    before = utcnow() - timedelta(seconds=1)
    async with sessions.begin() as s:
        await heartbeat(s, "telegram", uuid4(), "stopped", 300, claim=True)
        await persist_cooldown(s, "telegram", 3600)
    async with sessions() as s:
        assert await source_cooldown_until(s, "telegram", before) is None
        assert await source_cooldown_until(s, "telegram") > utcnow()
        status = await collector_status(s, cfg, utcnow())
        assert status["telegram"]["worker_state"] == "stopped"
        assert not status["telegram"]["worker_alive"]


async def test_verified_db_scopes_expand_without_name_guessing_or_secret_loss(analytics_storage):  # noqa: F811
    _, sessions, cfg = analytics_storage
    cfg = cfg.model_copy(update={"portals_auth_token": "synthetic-private-token"})
    # Validate this field to use the same SecretStr path as production.
    cfg = type(cfg).model_validate(cfg.model_dump())
    scope = MarketScope(
        collection_id="42",
        source_collection_id="verified-route",
        name="Synthetic",
        mapping_evidence="synthetic-two-gift-proof",
    )
    async with sessions.begin() as s:
        await put_catalogue(
            s,
            "portals",
            [Collection(id="42", name="Synthetic"), Collection(id="43", name="Unverified")],
        )
        await put_collection_mappings(s, "portals", [scope])
        result = await verified_settings(s, cfg)
        assert result.collection_ids("telegram") == ["42"]
        assert result.collection_ids("portals") == ["42"]
        assert result.portals_auth_token.get_secret_value() == "synthetic-private-token"
        assert await s.scalar(select(func.count()).select_from(CollectionRow)) == 2
        conflicting = cfg.model_copy(
            update={
                "portals_collections": [
                    scope.model_copy(update={"source_collection_id": "guessed"})
                ]
            }
        )
        with pytest.raises(ValueError, match="verified_scope_conflict"):
            await verified_settings(s, conflicting)
