"""GET-only views of immutable simulations. No marketplace requests or writes."""

import asyncio
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analytics.engine import View
from app.analytics.models import AnalyticsCapacityError, Currency, Policy
from app.config import Settings
from app.domain import Canonical, utcnow
from app.repository import analytics_data, simulation_results
from app.simulation.models import ReadPage, SignalBatch, SignalEvent, SignalKind, StoredResult
from app.simulation.signals import generate


class Options(Canonical):
    as_of: AwareDatetime
    run_id: UUID | None
    collection_id: str | None


def router(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> APIRouter:
    routes = APIRouter(tags=["read-only simulation"])

    def options(
        as_of: AwareDatetime | None = None,
        run_id: UUID | None = None,
        collection_id: Annotated[str | None, Query(pattern=r"^[1-9][0-9]*$")] = None,
    ) -> Options:
        cutoff = as_of or utcnow()
        if cutoff > utcnow():
            raise HTTPException(422, detail="future_as_of_not_supported")
        return Options(as_of=cutoff, run_id=run_id, collection_id=collection_id)

    async def stored(opts: Options) -> list[StoredResult]:
        try:
            async with asyncio.timeout(settings.analytics_timeout_seconds), sessions.begin() as s:
                await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                return await simulation_results(
                    s,
                    opts.as_of,
                    opts.run_id,
                    opts.collection_id,
                    settings.simulation_read_max_runs,
                )
        except AnalyticsCapacityError:
            raise HTTPException(503, detail="simulation_capacity_exceeded_use_run_filter") from None
        except Exception:
            raise HTTPException(503, detail="simulation_storage_unavailable") from None

    async def current(opts: Options, currency: Currency) -> SignalBatch:
        if opts.collection_id is None:
            raise HTTPException(422, detail="collection_id_required_for_current_signals")
        try:
            async with asyncio.timeout(settings.analytics_timeout_seconds):
                async with sessions.begin() as s:
                    await s.execute(
                        text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    )
                    data = await analytics_data(
                        s,
                        opts.collection_id,
                        currency,
                        opts.as_of,
                        max_rows=settings.analytics_max_rows,
                    )
                policy = Policy(
                    stale_after_seconds=settings.analytics_stale_seconds,
                    max_source_skew_seconds=settings.analytics_max_skew_seconds,
                    minimum_comparables=settings.analytics_min_comparables,
                )
                return await asyncio.to_thread(
                    lambda: generate(
                        View(data, opts.collection_id or "", currency, opts.as_of, policy)
                    )
                )
        except AnalyticsCapacityError:
            raise HTTPException(503, detail="simulation_capacity_exceeded") from None
        except Exception:
            raise HTTPException(503, detail="simulation_storage_unavailable") from None

    def page(items: list[dict], at: datetime, offset: int, limit: int) -> ReadPage:
        return ReadPage(
            as_of=at,
            items=tuple(items[offset : offset + limit]),
            items_available=len(items),
            offset=offset,
            limit=limit,
            truncated=offset + limit < len(items),
        )

    @routes.get("/signals/current", response_model=SignalBatch)
    async def current_signals(
        opts: Annotated[Options, Depends(options)], currency: Currency = "TON"
    ):
        return await current(opts, currency)

    @routes.get("/signals", response_model=ReadPage)
    async def signals(
        opts: Annotated[Options, Depends(options)],
        kind: SignalKind | None = None,
        source: str | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ):
        items: dict[str, dict] = {}
        for artifact in await stored(opts):
            for signal in artifact.result.signals:
                if (kind and signal.kind != kind) or (source and signal.source != source):
                    continue
                if signal.id not in items:
                    items[signal.id] = {
                        **signal.model_dump(mode="json"),
                        "run_ids": [],
                        "recorded_at": artifact.recorded_at.isoformat(),
                    }
                items[signal.id]["run_ids"].append(artifact.result.id)
        ordered = sorted(items.values(), key=lambda x: (x["timestamp"], x["id"]), reverse=True)
        return page(ordered, opts.as_of, offset, limit)

    @routes.get("/signals/{signal_id}", response_model=SignalEvent)
    async def signal_detail(
        signal_id: UUID, opts: Annotated[Options, Depends(options)], currency: Currency = "TON"
    ):
        for artifact in await stored(opts):
            for signal in artifact.result.signals:
                if signal.id == str(signal_id):
                    return signal
        if opts.collection_id is not None:
            for signal in (await current(opts, currency)).items:
                if signal.id == str(signal_id):
                    return signal
        raise HTTPException(404, detail="signal_not_available_at_cutoff")

    @routes.get("/paper/positions", response_model=ReadPage)
    async def positions(
        opts: Annotated[Options, Depends(options)],
        state: Annotated[str | None, Query(pattern="^(open|closed)$")] = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ):
        items = [
            {
                **p.model_dump(mode="json"),
                "run_id": a.result.id,
                "recorded_at": a.recorded_at.isoformat(),
                "state_as_of": a.result.end.isoformat(),
            }
            for a in await stored(opts)
            for p in a.result.positions
            if state is None or p.state == state
        ]
        return page(items, opts.as_of, offset, limit)

    @routes.get("/paper/trades", response_model=ReadPage)
    async def trades(
        opts: Annotated[Options, Depends(options)],
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ):
        items = [
            {
                **t.model_dump(mode="json"),
                "run_id": a.result.id,
                "recorded_at": a.recorded_at.isoformat(),
            }
            for a in await stored(opts)
            for t in a.result.trades
        ]
        return page(items, opts.as_of, offset, limit)

    @routes.get("/backtest/results", response_model=ReadPage)
    async def results(
        opts: Annotated[Options, Depends(options)],
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ):
        items = [
            {
                **a.result.model_dump(
                    mode="json", exclude={"signals", "orders", "positions", "trades", "equity"}
                ),
                "recorded_at": a.recorded_at.isoformat(),
            }
            for a in await stored(opts)
        ]
        return page(items, opts.as_of, offset, limit)

    return routes
