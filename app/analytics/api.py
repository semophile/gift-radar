"""GET-only analytics. Request handling never contacts a marketplace."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analytics.engine import View
from app.analytics.history import history
from app.analytics.models import (
    ComparableResult,
    Comparison,
    Currency,
    Current,
    Dataset,
    Filters,
    History,
    ListingPage,
    Opportunities,
    Policy,
)
from app.config import Settings
from app.domain import Canonical, utcnow
from app.repository import AnalyticsCapacityError, analytics_data

T = TypeVar("T", bound=Canonical)


class Options(Canonical):
    collection_id: str
    currency: Currency
    as_of: AwareDatetime
    filters: Filters
    policy: Policy


def router(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> APIRouter:
    routes = APIRouter(prefix="/analytics", tags=["read-only analytics"])

    def options(
        collection_id: Annotated[str, Query(pattern=r"^[1-9][0-9]*$", max_length=64)],
        currency: Currency = "TON",
        as_of: AwareDatetime | None = None,
        gift_id: UUID | None = None,
        model: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
        backdrop: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
        symbol: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
        stale_after_seconds: Annotated[int | None, Query(ge=1, le=86400)] = None,
        max_source_skew_seconds: Annotated[int | None, Query(ge=1, le=86400)] = None,
    ) -> Options:
        cutoff = as_of or utcnow()
        if cutoff > utcnow():
            raise HTTPException(422, detail="future_as_of_not_supported")
        return Options(
            collection_id=collection_id,
            currency=currency,
            as_of=cutoff,
            filters=Filters(
                gift_id=str(gift_id) if gift_id else None,
                model=model,
                backdrop=backdrop,
                symbol=symbol,
            ),
            policy=Policy(
                stale_after_seconds=stale_after_seconds or settings.analytics_stale_seconds,
                max_source_skew_seconds=(
                    max_source_skew_seconds or settings.analytics_max_skew_seconds
                ),
                minimum_comparables=settings.analytics_min_comparables,
            ),
        )

    async def compute(
        opts: Options,
        calculate: Callable[[Dataset], T],
        start: datetime | None = None,
    ) -> T:
        try:
            async with asyncio.timeout(settings.analytics_timeout_seconds):
                async with sessions.begin() as session:
                    await session.execute(
                        text(
                            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
                        )
                    )
                    data = await analytics_data(
                        session,
                        opts.collection_id,
                        opts.currency,
                        opts.as_of,
                        start,
                        settings.analytics_max_rows,
                        compact_attributes=start is None,
                    )
                # CPU work does not pause network collectors or the event loop.
                return await asyncio.to_thread(calculate, data)
        except AnalyticsCapacityError:
            raise HTTPException(503, detail="analytics_capacity_exceeded") from None
        except LookupError:
            raise HTTPException(404, detail="listing_not_observed_at_cutoff") from None
        except Exception:
            # Never expose SQL, connection strings, credentials or exception bodies.
            raise HTTPException(503, detail="analytics_unavailable") from None

    @routes.get("/current", response_model=Current)
    async def current(opts: Annotated[Options, Depends(options)]) -> Current:
        return await compute(
            opts,
            lambda data: View(
                data,
                opts.collection_id,
                opts.currency,
                opts.as_of,
                opts.policy,
                opts.filters,
            ).current(),
        )

    @routes.get("/compare", response_model=Comparison)
    async def compare(opts: Annotated[Options, Depends(options)]) -> Comparison:
        return await compute(
            opts,
            lambda data: View(
                data,
                opts.collection_id,
                opts.currency,
                opts.as_of,
                opts.policy,
                opts.filters,
            ).comparison(),
        )

    @routes.get("/history", response_model=History)
    async def floor_history(
        opts: Annotated[Options, Depends(options)],
        start: AwareDatetime | None = None,
        limit: Annotated[int, Query(ge=2, le=500)] = 500,
        window_seconds: Annotated[list[int] | None, Query(max_length=6)] = None,
    ) -> History:
        begin = start or opts.as_of - timedelta(days=1)
        if begin > opts.as_of or opts.as_of - begin > timedelta(days=31):
            raise HTTPException(422, detail="history_range_must_be_within_31_days")
        windows = tuple(sorted(set(window_seconds or [3600, 21600, 86400])))
        if any(seconds < 1 or seconds > 31 * 86400 for seconds in windows):
            raise HTTPException(422, detail="invalid_window_seconds")
        return await compute(
            opts,
            lambda data: history(
                data,
                opts.collection_id,
                opts.currency,
                opts.as_of,
                begin,
                opts.policy,
                opts.filters,
                limit,
                windows,
            ),
            begin,
        )

    @routes.get("/listings/{listing_id}/comparables", response_model=ComparableResult)
    async def comparables(
        listing_id: UUID,
        opts: Annotated[Options, Depends(options)],
    ) -> ComparableResult:
        # Gift filter would remove other comparable gifts, so use the full collection cohort.
        comp_filters = opts.filters.model_copy(update={"gift_id": None})
        return await compute(
            opts,
            lambda data: View(
                data,
                opts.collection_id,
                opts.currency,
                opts.as_of,
                opts.policy,
                comp_filters,
            ).comparable(str(listing_id)),
        )

    @routes.get("/opportunities", response_model=Opportunities)
    async def opportunities(
        opts: Annotated[Options, Depends(options)],
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> Opportunities:
        return await compute(
            opts,
            lambda data: View(
                data,
                opts.collection_id,
                opts.currency,
                opts.as_of,
                opts.policy,
                opts.filters,
            ).opportunities(limit),
        )

    @routes.get("/listings", response_model=ListingPage)
    async def listings(
        opts: Annotated[Options, Depends(options)],
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        include_stale: bool = True,
    ) -> ListingPage:
        def calculate(data: Dataset) -> ListingPage:
            view = View(
                data, opts.collection_id, opts.currency, opts.as_of, opts.policy, opts.filters
            )
            quotes = view.quotes if include_stale else view.fresh
            return ListingPage(
                as_of=opts.as_of,
                collection_id=opts.collection_id,
                currency=opts.currency,
                policy=opts.policy,
                items=tuple(view.ask(q) for q in quotes[offset : offset + limit]),
                observed_count=len(quotes),
                offset=offset,
                limit=limit,
                truncated=offset + limit < len(quotes),
            )

        return await compute(opts, calculate)

    return routes
