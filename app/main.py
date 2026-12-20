import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from typing import Any

import structlog
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import select, text

from app.adapters.base import MarketAdapter
from app.adapters.discovery import run_discovery
from app.adapters.getgems import GetgemsAdapter
from app.adapters.getgems_read import ReadApi
from app.adapters.portals import PortalsAdapter
from app.adapters.telegram import TelegramAdapter
from app.adapters.tonnel import TonnelAdapter
from app.analytics.api import router as analytics_router
from app.config import Settings
from app.coverage import router as coverage_router
from app.db import database, status_database
from app.domain import utcnow
from app.fragment import router as fragment_router
from app.fragment import run_observer
from app.getgems import router as getgems_router
from app.getgems import run_evidence as run_getgems_evidence
from app.getgems_flow.service import router as getgems_liquidity_router
from app.identity.api import router as identity_router
from app.identity.repository import run_reconciler
from app.models import CollectorRun, MarketplaceCheckpoint
from app.repository import source_cooldown_until
from app.research.api import router as research_router
from app.sales.api import router as sales_router
from app.scheduler import run_scheduled_collector
from app.simulation.api import router as simulation_router
from app.value_info.api import router as value_info_router
from app.value_info.worker import run_value_info_enrichment


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    logging.getLogger("pyrogram").disabled = True
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ]
    )
    engine, sessions = database(settings)
    status_engine, status_sessions = status_database(settings)
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
    )

    @asynccontextmanager
    async def lifespan(app):
        adapters: list[MarketAdapter] = (
            [
                cls(settings)
                for cls in (TelegramAdapter, PortalsAdapter, TonnelAdapter)
                if getattr(settings, cls.source + "_enabled")
            ]
            if settings.collectors_enabled and not settings.getgems_liquidity_enabled
            else []
        )
        getgems = None
        if settings.collectors_enabled and settings.getgems_enabled:
            getgems = GetgemsAdapter(settings)
            async with sessions() as session:
                checkpoint = await session.get(MarketplaceCheckpoint, ("getgems", "worker"))
                rate = await session.get(MarketplaceCheckpoint, ("getgems", "rate"))
                cooldown = await source_cooldown_until(session, "getgems")
            rate_state = dict(
                rate.state if rate else checkpoint.state.get("rate_state", {}) if checkpoint else {}
            )
            if cooldown:
                rate_state["cooldown_until_epoch_seconds"] = max(
                    rate_state.get("cooldown_until_epoch_seconds", 0), cooldown.timestamp()
                )
            if rate_state:
                await getgems.client.close()
                getgems.client = ReadApi(
                    settings.getgems_api_key,
                    rate_state=rate_state,
                    request_gap_seconds=max(1, settings.request_interval_seconds),
                )
            adapters.append(getgems)
        tasks = [
            asyncio.create_task(
                run_scheduled_collector(adapter, sessions, engine, settings), name=adapter.source
            )
            for adapter in adapters
        ]
        if getgems is not None:
            tasks.append(
                asyncio.create_task(
                    run_getgems_evidence(getgems, sessions, engine, settings),
                    name="getgems_evidence",
                )
            )
        if settings.telegram_value_info_enabled and settings.telegram_configured:
            telegram = next((a for a in adapters if isinstance(a, TelegramAdapter)), None)
            if telegram is not None:
                tasks.append(
                    asyncio.create_task(
                        run_value_info_enrichment(telegram, sessions, engine, settings),
                        name="telegram_value_info",
                    )
                )
        if (
            settings.collectors_enabled
            and settings.discovery_enabled
            and not settings.getgems_liquidity_enabled
        ):
            tasks.append(asyncio.create_task(run_discovery(settings), name="discovery"))
        if (
            settings.collectors_enabled
            and settings.fragment_research_enabled
            and not settings.getgems_liquidity_enabled
        ):
            tasks.append(
                asyncio.create_task(
                    run_observer(sessions, engine, settings), name="fragment_research"
                )
            )
        if settings.collectors_enabled and not settings.getgems_liquidity_enabled:
            tasks.append(
                asyncio.create_task(
                    run_reconciler(sessions, settings.identity_reconcile_seconds),
                    name="canonical_identity_evidence",
                )
            )
        app.state.runtime_tasks = tasks
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            for adapter in adapters:
                await adapter.close()
            await redis.aclose()
            await status_engine.dispose()
            await engine.dispose()

    app = FastAPI(title="GIFT RADAR", version="0.5.0", lifespan=lifespan)
    app.include_router(analytics_router(sessions, settings))
    app.include_router(simulation_router(sessions, settings))
    app.include_router(research_router(sessions, settings))
    app.include_router(value_info_router(sessions, settings))
    app.include_router(sales_router(status_sessions, settings))
    app.include_router(fragment_router(sessions, settings))
    app.include_router(coverage_router(status_sessions, settings))
    app.include_router(identity_router(status_sessions, settings))
    app.include_router(getgems_router(status_sessions, settings))
    app.include_router(getgems_liquidity_router(status_sessions))

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "mode": settings.app_mode,
            "live_execution": False,
            "product_mode": "getgems_only" if settings.getgems_liquidity_enabled else "legacy",
            "workers": [
                t.get_name() for t in getattr(app.state, "runtime_tasks", []) if not t.done()
            ],
        }

    @app.get("/health/db")
    async def health_db():
        try:
            async with asyncio.timeout(3), engine.connect() as conn:
                await conn.execute(text("SELECT 1 FROM alembic_version"))
            return {"status": "ok"}
        except Exception:
            return JSONResponse({"status": "unavailable"}, status_code=503)

    @app.get("/health/redis")
    async def health_redis():
        if not settings.redis_enabled:
            return {"status": "disabled", "required": False, "persistence": "postgresql"}
        try:
            await redis.ping()
            return {"status": "ok"}
        except Exception:
            return JSONResponse({"status": "unavailable"}, status_code=503)

    @app.get("/health/collectors")
    async def health_collectors():
        try:
            async with asyncio.timeout(3), sessions() as session:
                states: dict[str, dict[str, Any]] = {}
                adapter_classes = (
                    TelegramAdapter,
                    PortalsAdapter,
                    TonnelAdapter,
                ) + ((GetgemsAdapter,) if settings.getgems_enabled else ())
                for adapter_class in adapter_classes:
                    source = adapter_class.source
                    if settings.getgems_liquidity_enabled and source != "getgems":
                        states[source] = {"status": "paused", "reason": "getgems_only_product"}
                        continue
                    if not getattr(settings, source + "_enabled"):
                        states[source] = {"status": "disabled"}
                        continue
                    run = await session.scalar(
                        select(CollectorRun)
                        .where(CollectorRun.source == source)
                        .order_by(CollectorRun.started_at.desc())
                        .limit(1)
                    )
                    if run is None:
                        states[source] = {"status": "not_started"}
                        continue
                    stale = (utcnow() - run.started_at).total_seconds() > (
                        settings.collect_interval_seconds
                        + (settings.request_timeout_seconds + settings.request_interval_seconds + 5)
                        * (settings.max_retries + 1)
                        * settings.max_pages
                        * max(1, len(settings.collection_ids(source)))
                    )
                    states[source] = {
                        "status": "stale" if stale else run.status,
                        "started_at": run.started_at,
                        "ended_at": run.ended_at,
                        "records_seen": run.records_seen,
                        "records_created": run.records_created,
                        "records_updated": run.records_updated,
                        "latency_ms": run.latency_ms,
                        "error_code": run.error_code,
                        "capabilities": asdict(adapter_class.capabilities),
                    }
                return states
        except Exception:
            return JSONResponse({"status": "unavailable"}, status_code=503)

    return app
