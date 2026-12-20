"""Local preview only: independent process, dedicated read-only DB pool, no workers."""

import base64
import json
import os
import secrets
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import Settings
from app.db import status_database
from app.models import MarketplaceEvidence
from presentation.reader import ROOT, Reader, clock


def cursor_encode(dto, at):
    return (
        base64.urlsafe_b64encode(
            json.dumps([dto.noticed_at.isoformat(), dto.id, at.isoformat()]).encode()
        )
        .decode()
        .rstrip("=")
    )


def cursor_decode(value):
    if not value:
        return None, None
    try:
        if len(value) > 512:
            raise ValueError
        stamp, identity, asof = json.loads(
            base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        )
        if len(identity) > 64:
            raise ValueError
        return (clock(stamp), identity), clock(asof)
    except (ValueError, TypeError, UnicodeError):
        raise HTTPException(422, "Invalid cursor") from None


def create_app(
    sessions=None, stale_seconds=None, bridge_token=None, telegram_auth=None, allowed_origins=()
):
    # Capture configuration at startup. Never accept a token from the URL.
    bridge_token = bridge_token or os.environ.get("RADAR_PRESENTATION_BRIDGE_TOKEN")
    engine = None
    if sessions is None:
        settings = Settings()
        engine, sessions = status_database(settings)
        stale_seconds = settings.analytics_stale_seconds
    reader = Reader(sessions, stale_seconds or 900)
    requests: deque[float] = deque()

    @asynccontextmanager
    async def lifespan(app):
        yield
        if engine:
            await engine.dispose()

    app = FastAPI(
        title="Gift Radar presentation",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if telegram_auth:
            try:
                telegram_auth.verify(request.headers.get("X-Telegram-Init-Data", ""))
            except ValueError:
                return JSONResponse({"detail": "FORBIDDEN"}, status_code=403)
            if request.method != "GET" or not request.url.path.startswith("/ui/"):
                return JSONResponse({"detail": "FORBIDDEN"}, status_code=403)
            now = time.monotonic()
            while requests and requests[0] <= now - 60:
                requests.popleft()
            if len(requests) >= 60:
                return JSONResponse(
                    {"detail": "RATE_LIMITED"}, status_code=429, headers={"Retry-After": "60"}
                )
            requests.append(now)
        elif bridge_token:
            supplied = request.headers.get("X-Radar-Bridge-Token", "")
            if not secrets.compare_digest(supplied.encode(), bridge_token.encode()):
                return JSONResponse({"detail": "FORBIDDEN"}, status_code=403)
            if request.method != "GET" or not request.url.path.startswith("/ui/"):
                return JSONResponse({"detail": "FORBIDDEN"}, status_code=403)
        if request.client and request.client.host not in ("127.0.0.1", "::1", "testclient"):
            return JSONResponse({"detail": "Local preview only"}, status_code=403)
        try:
            response = await call_next(request)
        except (SQLAlchemyError, TimeoutError):
            return JSONResponse({"detail": "UI_READ_UNAVAILABLE"}, status_code=503)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    async def page(current, limit, cursor, filter_name):
        before, at = cursor_decode(cursor)
        at = at or datetime.now(UTC)
        if at > datetime.now(UTC):
            raise HTTPException(422, "Future cursor")
        records = await reader.candidates(at, before, limit + 1)
        scanned, more = records[:limit], len(records) > limit
        selected = []
        for d in scanned:
            if current and (
                d.research_only
                or d.status not in ("OBSERVING",)
                or (at - d.observed_at).total_seconds() > reader.stale_seconds
            ):
                continue
            if filter_name == "RESEARCH" and not d.research_only:
                continue
            if filter_name == "WATCH" and d.signal_type not in ("WATCH", "HOT_FLOW"):
                continue
            status_filters = {
                "SOLD": "PROVIDER_SOLD",
                "REPRICED": "REPRICED",
                "CANCELLED": "CANCELLED",
            }
            if filter_name in status_filters and d.status != status_filters[filter_name]:
                continue
            selected.append(d.model_dump(mode="json"))
        return {
            "items": selected,
            "next_cursor": cursor_encode(scanned[-1], at) if more else None,
            "as_of": at.isoformat(),
            "paper_only": True,
            "current_requires_fresh_evidence": True,
        }

    @app.get("/ui/candidates")
    async def candidates(limit: int = Query(20, ge=1, le=50), cursor: str | None = None):
        return await page(True, limit, cursor, "ALL")

    @app.get("/ui/history")
    async def history(
        limit: int = Query(20, ge=1, le=50),
        cursor: str | None = None,
        filter: str = Query("ALL", pattern="^(ALL|RESEARCH|WATCH|SOLD|REPRICED|CANCELLED)$"),
    ):
        return await page(False, limit, cursor, filter)

    @app.get("/ui/candidates/{identity}")
    async def detail(identity: str):
        if len(identity) > 64 or not all(c in "0123456789abcdef-" for c in identity):
            raise HTTPException(404, "Candidate unavailable")
        records = await reader.candidates(datetime.now(UTC), limit=1, identity=identity)
        if not records:
            raise HTTPException(404, "Candidate unavailable")
        return records[0]

    @app.get("/ui/collections")
    async def collections(
        limit: int = Query(50, ge=1, le=100), cursor: int = Query(0, ge=0, le=2000)
    ):
        at = datetime.now(UTC)
        async with reader.sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='4000ms'"))
            known = (
                await session.scalars(
                    select(MarketplaceEvidence)
                    .where(
                        MarketplaceEvidence.source == "getgems",
                        MarketplaceEvidence.kind == "collection_registry",
                        MarketplaceEvidence.observed_at <= at,
                        MarketplaceEvidence.ingested_at <= at,
                    )
                    .order_by(MarketplaceEvidence.observed_at.desc())
                    .limit(1001)
                )
            ).all()
        registry: dict[str, str | None] = {}
        for row in known:
            body = row.payload.get("data", {})
            if row.source_collection_id and body.get("address") == row.source_collection_id:
                registry.setdefault(row.source_collection_id, body.get("name"))
        rows = sorted(registry.items())
        return {
            "items": [{"address": k, "name": v} for k, v in rows[cursor : cursor + limit]],
            "next_cursor": cursor + limit if cursor + limit < len(rows) else None,
            "coverage": "observed_registry",
            "partial": len(known) > 1000,
        }

    @app.get("/ui/status")
    async def status():
        return {
            "presentation": "LOCAL_READ_ONLY",
            "mode": "paper",
            "source": "getgems",
            "api_version": "ui-v1",
            "as_of": datetime.now(UTC).isoformat(),
            "research_projection": "offline_frozen_research",
            "engine_status": "unknown",
            "live_execution": False,
        }

    dist = ROOT / "flipmaxxingbot/dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(allowed_origins),
            allow_methods=["GET"],
            allow_headers=["X-Telegram-Init-Data", "ngrok-skip-browser-warning"],
            allow_credentials=False,
        )
    return app


app = create_app()
