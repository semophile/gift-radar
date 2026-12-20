"""Separate local learning service; the existing collector/API is left running."""

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.config import Settings
from app.db import database
from app.flip.api import router as flip_router
from app.flip.worker import run_worker as run_flip_worker
from app.getgems_flow.service import run_worker as run_liquidity_worker
from app.learning.api import router
from app.learning.worker import run_worker
from app.sales.worker import run_worker as run_sales_worker
from app.tonapi import router as tonapi_router
from app.tonapi import run_worker as run_tonapi_worker


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    engine, sessions = database(cfg)

    @asynccontextmanager
    async def lifespan(app):
        liquidity_task = (
            asyncio.create_task(
                run_liquidity_worker(engine, sessions, cfg), name="getgems_liquidity"
            )
            if cfg.getgems_liquidity_enabled or cfg.getgems_liquidity_shadow_enabled
            else None
        )
        flip_task = (
            asyncio.create_task(run_flip_worker(engine, sessions, cfg), name="flip_research")
            if cfg.flip_research_enabled and not cfg.getgems_liquidity_enabled
            else None
        )
        task = (
            asyncio.create_task(run_worker(engine, sessions, cfg), name="legacy_ask_learning")
            if cfg.learning_enabled and not cfg.getgems_liquidity_enabled
            else None
        )
        sales_task = (
            asyncio.create_task(
                run_sales_worker(engine, sessions, cfg), name="legacy_sales_research"
            )
            if cfg.learning_enabled
            and cfg.sales_research_enabled
            and not cfg.getgems_liquidity_enabled
            else None
        )
        tonapi_task = (
            asyncio.create_task(run_tonapi_worker(engine, sessions, cfg), name="tonapi_shadow")
            if cfg.tonapi_enabled
            else None
        )
        app.state.runtime_tasks = [liquidity_task, flip_task, task, sales_task, tonapi_task]
        try:
            yield
        finally:
            if liquidity_task:
                liquidity_task.cancel()
                with suppress(asyncio.CancelledError):
                    await liquidity_task
            if flip_task:
                flip_task.cancel()
                with suppress(asyncio.CancelledError):
                    await flip_task
            if tonapi_task:
                tonapi_task.cancel()
                with suppress(asyncio.CancelledError):
                    await tonapi_task
            if sales_task:
                sales_task.cancel()
                with suppress(asyncio.CancelledError):
                    await sales_task
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await engine.dispose()

    app = FastAPI(title="Gift Radar Learning", version="0.6.0", lifespan=lifespan)
    app.include_router(router(sessions))
    app.include_router(tonapi_router(sessions, cfg))
    app.include_router(flip_router(sessions))

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "mode": "paper",
            "collectors_started": False,
            "live_execution": False,
            "learning_enabled": cfg.learning_enabled and not cfg.getgems_liquidity_enabled,
            "product_mode": "getgems_only" if cfg.getgems_liquidity_enabled else "legacy",
            "workers": [
                t.get_name() for t in getattr(app.state, "runtime_tasks", []) if t and not t.done()
            ],
        }

    return app
