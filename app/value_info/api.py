"""GET-only provider provenance; no requests, training or mutations on reads."""

import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import func, select, text

from app.config import Settings
from app.domain import utcnow
from app.models import Gift, ProviderReportedLastSaleRow, ProviderValueSnapshot, ValueInfoRun
from app.value_info.coverage import coverage
from app.value_info.repository import PROVENANCE, hourly_budget_used, values_as_of


def router(sessions, settings: Settings) -> APIRouter:
    routes = APIRouter(prefix="/value-info", tags=["read-only provider estimates"])

    @routes.get("/status")
    async def status():
        try:
            async with asyncio.timeout(10), sessions.begin() as session:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                run = await session.scalar(
                    select(ValueInfoRun).order_by(ValueInfoRun.started_at.desc()).limit(1)
                )
                counts = {}
                for label, model in (
                    ("estimate_snapshots", ProviderValueSnapshot),
                    ("distinct_latest_sale_claims", ProviderReportedLastSaleRow),
                ):
                    counts[label] = await session.scalar(select(func.count()).select_from(model))
                latest = await session.scalar(select(func.max(ProviderValueSnapshot.observed_at)))
                used = await hourly_budget_used(session, utcnow())
                coverage_status = await coverage(session, utcnow())
            return {
                "enabled": (
                    settings.collectors_enabled
                    and settings.telegram_value_info_enabled
                    and settings.telegram_configured
                ),
                "status": run.status if run else "not_started",
                "run_id": run.id if run else None,
                "started_at": run.started_at if run else None,
                "heartbeat_at": run.heartbeat_at if run else None,
                "ended_at": run.ended_at if run else None,
                "attempted": run.attempted if run else 0,
                "saved": run.saved if run else 0,
                "failed": run.failed if run else 0,
                "error_code": run.error_code if run else None,
                "latest_observed_at": latest,
                "freshness_seconds": (utcnow() - latest).total_seconds() if latest else None,
                "interval_seconds": settings.telegram_value_info_interval_seconds,
                "batch_size": settings.telegram_value_info_batch_size,
                "hourly_rpc_budget": settings.telegram_value_info_hourly_rpc_budget,
                "hourly_rpc_used": used,
                "hourly_rpc_remaining": max(
                    0, settings.telegram_value_info_hourly_rpc_budget - used
                ),
                "watch_interval_seconds": settings.telegram_value_info_watch_seconds,
                "provenance": PROVENANCE,
                **counts,
                "coverage": coverage_status,
            }
        except Exception:
            raise HTTPException(503, "provider_value_storage_unavailable") from None

    @routes.get("/coverage")
    async def coverage_view(as_of: AwareDatetime | None = None):
        at = as_of or utcnow()
        if at > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        try:
            async with (
                asyncio.timeout(settings.analytics_timeout_seconds),
                sessions.begin() as session,
            ):
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                return await coverage(session, at, detailed=True)
        except Exception:
            raise HTTPException(503, "provider_coverage_unavailable") from None

    @routes.get("/gifts/{gift_id}")
    async def gift_values(
        gift_id: UUID,
        as_of: AwareDatetime | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ):
        at = as_of or utcnow()
        if at > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        try:
            async with asyncio.timeout(10), sessions.begin() as session:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                if not await session.get(Gift, gift_id):
                    raise HTTPException(404, "gift_not_found")
                return await values_as_of(session, gift_id, at, limit)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "provider_value_storage_unavailable") from None

    return routes
