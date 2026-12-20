"""Independent read-only source polling with PostgreSQL locks, never execution."""

import asyncio
from contextlib import suppress
from datetime import timedelta
from uuid import UUID, uuid4

import structlog
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.adapters.base import MarketAdapter
from app.adapters.marketplace import ConfiguredMarket
from app.collector import collect_once
from app.config import Settings
from app.domain import utcnow
from app.models import CollectorRun
from app.repository import (
    heartbeat,
    persist_cooldown,
    recover_interrupted_runs,
    source_cooldown_until,
    verified_settings,
)

log = structlog.get_logger()
# Stable keys; locks are scoped to the database and released on rollback/cancellation.
LOCK_KEYS = {"telegram": 719304201, "portals": 719304202, "tonnel": 719304203, "getgems": 719304204}


async def scheduled_once(
    adapter: MarketAdapter,
    sessions,
    engine: AsyncEngine,
    settings: Settings,
    owner_id: UUID | None = None,
    enforce_interval: bool = False,
) -> str:
    async with engine.begin() as guard:
        acquired = await guard.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK_KEYS[adapter.source]}
        )
        if not acquired:
            return "already_running"
        async with sessions.begin() as session:
            recovered = await recover_interrupted_runs(session, adapter.source)
            cooldown = await source_cooldown_until(session, adapter.source)
            if cooldown and utcnow() < cooldown:
                if owner_id:
                    await heartbeat(
                        session,
                        adapter.source,
                        owner_id,
                        "cooldown",
                        settings.collect_interval_seconds,
                        "read_rate_limit",
                        claim=True,
                    )
                return "cooldown"
            if enforce_interval and not recovered:
                ended = await session.scalar(
                    select(CollectorRun.ended_at)
                    .where(
                        CollectorRun.source == adapter.source, CollectorRun.ended_at.is_not(None)
                    )
                    .order_by(CollectorRun.ended_at.desc())
                    .limit(1)
                )
                if ended and utcnow() < ended + timedelta(
                    seconds=settings.collect_interval_seconds
                ):
                    if owner_id:
                        await heartbeat(
                            session,
                            adapter.source,
                            owner_id,
                            "waiting",
                            settings.collect_interval_seconds,
                            claim=True,
                        )
                    return "not_due"
            if settings.use_verified_db_scopes:
                settings = await verified_settings(session, settings)
                adapter.settings = settings
                if isinstance(adapter, ConfiguredMarket):
                    adapter.scopes = {
                        s.collection_id: s for s in settings.market_scopes(adapter.source)
                    }
            if owner_id:
                await heartbeat(
                    session,
                    adapter.source,
                    owner_id,
                    "collecting",
                    settings.collect_interval_seconds,
                    claim=True,
                )
        try:
            return await collect_once(adapter, sessions, settings)
        finally:
            async with sessions.begin() as session:
                await persist_cooldown(
                    session, adapter.source, getattr(adapter, "cooldown_remaining_seconds", 0.0)
                )


async def run_scheduled_collector(
    adapter: MarketAdapter, sessions, engine: AsyncEngine, settings: Settings
):
    owner = uuid4()
    state = {"status": "starting", "error": None}

    async def pulse():
        while True:
            try:
                if sessions is not None:
                    async with sessions.begin() as session:
                        await heartbeat(
                            session,
                            adapter.source,
                            owner,
                            state["status"] or "unknown",
                            settings.collect_interval_seconds,
                            state["error"],
                        )
            except Exception as exc:
                log.error(
                    "collector_heartbeat_unavailable",
                    source=adapter.source,
                    error_code=type(exc).__name__,
                )
            await asyncio.sleep(settings.collector_heartbeat_seconds)

    task = asyncio.create_task(pulse())
    try:
        while True:
            try:
                state["status"], state["error"] = "collecting", None
                outcome = await scheduled_once(adapter, sessions, engine, settings, owner, True)
                state["status"] = (
                    outcome if outcome in ("already_running", "not_due", "cooldown") else "waiting"
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                state["status"], state["error"] = "storage_unavailable", type(exc).__name__
                log.error(
                    "collector_storage_unavailable",
                    source=adapter.source,
                    error_code=type(exc).__name__,
                )
            # Recheck due time frequently; interval is durable across restarts.
            await asyncio.sleep(min(settings.collect_interval_seconds, 30))
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        if sessions is not None:
            with suppress(Exception):
                async with sessions.begin() as session:
                    await heartbeat(
                        session, adapter.source, owner, "stopped", settings.collect_interval_seconds
                    )
