"""Independent loopback-only private bot service. No core lifecycle hooks."""

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from app.alerts.config import AlertSettings
from app.alerts.repository import checkpoint
from app.alerts.worker import run
from app.config import Settings
from app.db import database
from app.domain import utcnow


def create_app(settings: AlertSettings | None = None, db_settings: Settings | None = None):
    cfg = settings or AlertSettings()
    engine, sessions = database(db_settings or Settings())

    @asynccontextmanager
    async def lifespan(app):
        async def supervised():
            while cfg.flip_alerts_enabled and cfg.configured:
                try:
                    await run(engine, sessions, cfg)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass  # Never log request URLs or private payloads.
                await asyncio.sleep(30)

        task = asyncio.create_task(supervised(), name="private_alert_bot")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await engine.dispose()

    app = FastAPI(title="Gift Radar Private Alerts", lifespan=lifespan)

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "mode": "paper",
            "collectors_started": False,
            "live_execution": False,
        }

    @app.get("/alerts/status")
    async def status():
        if not cfg.configured:
            return {"status": "BOT_CODE_READY_NOT_CONFIGURED", "paper_only": True}
        if not cfg.flip_alerts_enabled:
            return {"status": "DISABLED", "paper_only": True}
        try:
            async with sessions.begin() as s:
                await s.execute(text("SET TRANSACTION READ ONLY"))
                await s.execute(text("SET LOCAL statement_timeout='1000ms'"))
                state = await checkpoint(s, "state:" + cfg.chat_ref)
            if utcnow().timestamp() - state.get("refreshed_epoch", 0) > 180:
                state = {**state, "status": "STALE"}
            return state
        except Exception:
            raise HTTPException(503, "alert_status_unavailable") from None

    return app
