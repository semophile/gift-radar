"""Paginated database-only identity diagnostics; no reconciliation in GET handlers."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi.routing import APIRoute
from pydantic import AwareDatetime
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.domain import utcnow
from app.identity.engine import CONFIRMED, CONFLICT, comparable_levels, spreads
from app.identity.models import IdentityEvidence
from app.identity.repository import IdentityCapacityError, asks, latest_evidence, status_totals
from app.models import (
    Listing,
    ListingSnapshot,
    OfficialSaleEvidence,
    OwnerObservation,
    ProviderReportedLastSaleRow,
)
from app.status_cache import StatusCache, StatusReadUnavailable


def serialize(row: IdentityEvidence) -> dict:
    return {
        "id": str(row.id),
        "canonical_gift_id": str(row.canonical_gift_id) if row.canonical_gift_id else None,
        "source": row.source,
        "source_listing_id": row.source_listing_id,
        "source_gift_id": row.source_gift_id,
        "source_url": row.source_url,
        "observed_at": row.observed_at.isoformat(),
        "ingested_at": row.ingested_at.isoformat(),
        "identity_version": row.identity_version,
        "status": row.status,
        "conflict_reason": row.conflict_reason,
        "identity_evidence": row.identity_evidence,
    }


def cutoff(as_of: AwareDatetime | None) -> datetime:
    at = as_of or utcnow()
    if at > utcnow():
        raise HTTPException(422, detail="future_as_of_not_supported")
    return at


def page(items: list, offset: int, limit: int, at: datetime) -> dict:
    return {
        "as_of": at.isoformat(),
        "items": items[offset : offset + limit],
        "total": len(items),
        "offset": offset,
        "limit": limit,
        "next_offset": offset + limit if offset + limit < len(items) else None,
        "market_complete": False,
    }


async def readonly(session: AsyncSession) -> None:
    await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    await session.execute(text("SET LOCAL statement_timeout = '15000ms'"))
    # The exact ~90k-subject aggregate spills even with 8MB; keep this bounded
    # read transaction in memory rather than thrashing the collector's SSD.
    await session.execute(text("SET LOCAL work_mem = '64MB'"))


def router(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> APIRouter:
    class SafeReadRoute(APIRoute):
        def get_route_handler(self):
            original = super().get_route_handler()

            async def handle(request):
                try:
                    return await original(request)
                except IdentityCapacityError:
                    raise HTTPException(503, detail="identity_capacity_exceeded") from None
                except (SQLAlchemyError, StatusReadUnavailable):
                    raise HTTPException(503, detail="identity_database_unavailable") from None

            return handle

    routes = APIRouter(tags=["read-only canonical evidence"], route_class=SafeReadRoute)

    status_cache = StatusCache(refresh_ahead_seconds=30)

    async def load_status(at: datetime):
        async with sessions.begin() as session:
            await readonly(session)
            totals = await status_totals(session, at)
            quotes = await asks(
                session,
                at,
                multi_source_only=True,
                fresh_since=at - timedelta(seconds=settings.analytics_stale_seconds),
            )
        counts = totals["counts"]
        comparisons = spreads(
            quotes, at, settings.analytics_stale_seconds, settings.analytics_max_skew_seconds
        )
        fragment = totals["fragment"]
        return {
            "as_of": at.isoformat(),
            "confirmed_mappings": counts.get(CONFIRMED, 0),
            "probable": counts.get("CANONICAL_PROBABLE", 0),
            "conflicts": counts.get(CONFLICT, 0),
            "unresolved": counts.get("UNRESOLVED", 0),
            "confirmed_cross_source_gifts": totals["confirmed_cross_source_gifts"],
            "same_gift_multi_source_active": len(
                {
                    p["canonical_gift_id"]
                    for p in comparisons
                    if max(p["source_a_age_seconds"], p["source_b_age_seconds"])
                    <= settings.analytics_stale_seconds
                }
            ),
            "fresh_simultaneous_same_gift_spreads": sum(
                p["status"] == "OBSERVED_SAME_GIFT_SPREAD" for p in comparisons
            ),
            "fragment": {
                "evidence_count": sum(fragment.values()),
                "evidence_count_basis": "latest source-native subject/currency decisions",
                "canonical_matches": fragment.get(CONFIRMED, 0),
                "probable": fragment.get("CANONICAL_PROBABLE", 0),
                "conflicts": fragment.get(CONFLICT, 0),
                "mapping_status": "UNVERIFIED" if not fragment.get(CONFIRMED, 0) else CONFIRMED,
            },
            "listing_execution_confirmed": False,
            "trading_enabled": False,
        }

    @routes.get("/identity/status")
    async def status(as_of: AwareDatetime | None = None):
        if as_of is not None:
            return await load_status(cutoff(as_of))
        return await status_cache.get(load_status)

    @routes.get("/identity/conflicts")
    async def conflicts(
        as_of: AwareDatetime | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ):
        at = cutoff(as_of)
        async with sessions.begin() as session:
            await readonly(session)
            query = select(IdentityEvidence).where(
                IdentityEvidence.status == CONFLICT,
                IdentityEvidence.observed_at <= at,
                IdentityEvidence.ingested_at <= at,
            )
            total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
            rows = (
                await session.scalars(
                    query.order_by(IdentityEvidence.observed_at.desc(), IdentityEvidence.id)
                    .offset(offset)
                    .limit(limit)
                )
            ).all()
        return {
            "as_of": at.isoformat(),
            "items": [serialize(r) for r in rows],
            "total": total,
            "offset": offset,
            "limit": limit,
            "next_offset": offset + limit if offset + limit < total else None,
        }

    @routes.get("/identity/canonical/{gift_id}")
    async def canonical(
        gift_id: UUID,
        as_of: AwareDatetime | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ):
        at = cutoff(as_of)
        # UNION-like bounded timeline, with each history category paged before merge.
        # 5x(offset+limit) bound is explicit; no source-history mutations.
        if offset > 10000:
            raise HTTPException(422, detail="timeline_offset_capacity_exceeded")
        timeline: list[dict] = []
        async with sessions.begin() as session:
            await readonly(session)
            evidence = await latest_evidence(session, at, gift_id)
            historical = (
                select(
                    ListingSnapshot.id,
                    func.lag(ListingSnapshot.price)
                    .over(
                        partition_by=ListingSnapshot.listing_id,
                        order_by=(
                            ListingSnapshot.observed_at,
                            ListingSnapshot.ingested_at,
                            ListingSnapshot.id,
                        ),
                    )
                    .label("previous_price"),
                    func.lag(ListingSnapshot.status)
                    .over(
                        partition_by=ListingSnapshot.listing_id,
                        order_by=(
                            ListingSnapshot.observed_at,
                            ListingSnapshot.ingested_at,
                            ListingSnapshot.id,
                        ),
                    )
                    .label("previous_status"),
                )
                .join(Listing)
                .where(
                    Listing.gift_id == gift_id,
                    ListingSnapshot.observed_at <= at,
                    ListingSnapshot.ingested_at <= at,
                )
                .subquery()
            )
            listing_rows = (
                await session.execute(
                    select(
                        ListingSnapshot,
                        Listing,
                        historical.c.previous_price,
                        historical.c.previous_status,
                    )
                    .join(historical, historical.c.id == ListingSnapshot.id)
                    .join(Listing, Listing.id == ListingSnapshot.listing_id)
                    .where(
                        Listing.gift_id == gift_id,
                        ListingSnapshot.observed_at <= at,
                        ListingSnapshot.ingested_at <= at,
                    )
                    .order_by(ListingSnapshot.observed_at.desc(), ListingSnapshot.id)
                    .limit(offset + limit + 1)
                )
            ).all()
            for snapshot, listing, previous_price, previous_status in listing_rows:
                kind = "listing_observation"
                if snapshot.status != "listed":
                    kind = "missing_unconfirmed"
                elif previous_status is None:
                    kind = "source_appeared"
                elif previous_status != "listed":
                    kind = "relisted"
                elif previous_price != snapshot.price:
                    kind = "repricing"
                timeline.append(
                    {
                        "kind": kind,
                        "source": listing.source,
                        "source_listing_id": listing.source_listing_id,
                        "observed_at": snapshot.observed_at.isoformat(),
                        "ingested_at": snapshot.ingested_at.isoformat(),
                        "price": str(snapshot.price) if snapshot.price is not None else None,
                        "currency": snapshot.currency,
                        "status": snapshot.status,
                        "sale_confirmed": False,
                        "source_snapshot_id": str(snapshot.id),
                        "freshness_seconds": (at - snapshot.observed_at).total_seconds(),
                    }
                )
            models: list[
                tuple[
                    type[OfficialSaleEvidence]
                    | type[ProviderReportedLastSaleRow]
                    | type[OwnerObservation],
                    str,
                ]
            ] = [
                (OfficialSaleEvidence, "confirmed_new_sale_transition"),
                (ProviderReportedLastSaleRow, "historical_sale_claim"),
                (OwnerObservation, "owner_observation"),
            ]
            for model, kind in models:
                events = (
                    await session.scalars(
                        select(model)
                        .where(
                            model.gift_id == gift_id,
                            model.observed_at <= at,
                            model.ingested_at <= at,
                        )
                        .order_by(model.observed_at.desc(), model.id)
                        .limit(offset + limit + 1)
                    )
                ).all()
                typed_events = cast(
                    Sequence[OfficialSaleEvidence | ProviderReportedLastSaleRow | OwnerObservation],
                    events,
                )
                for event in typed_events:
                    data: dict[str, Any] = {
                        "kind": kind,
                        "observed_at": event.observed_at.isoformat(),
                        "ingested_at": event.ingested_at.isoformat(),
                        "source_event_id": str(event.id),
                    }
                    if isinstance(event, OwnerObservation):
                        if event.owner_changed:
                            data["kind"] = "owner_change"
                        data["owner_changed"] = event.owner_changed
                        data["owner_identity"] = (
                            None  # Never export owner fingerprints/private identities.
                        )
                    else:
                        data["currency"] = event.currency
                        data["provider_price_minor"] = event.price_minor
                        data["native_execution_confirmed"] = False
                    timeline.append(data)
            identities = (
                await session.scalars(
                    select(IdentityEvidence)
                    .where(
                        IdentityEvidence.canonical_gift_id == gift_id,
                        IdentityEvidence.observed_at <= at,
                        IdentityEvidence.ingested_at <= at,
                    )
                    .order_by(IdentityEvidence.observed_at.desc(), IdentityEvidence.id)
                    .limit(offset + limit + 1)
                )
            ).all()
            timeline.extend(
                {
                    "kind": "identity_conflict" if e.status == CONFLICT else "identity_evidence",
                    **serialize(e),
                }
                for e in identities
            )
        timeline.sort(
            key=lambda item: (
                item["observed_at"],
                item.get("source_event_id", item.get("source_snapshot_id", item.get("id", ""))),
            ),
            reverse=True,
        )
        result = page(timeline, offset, limit, at)
        result["total"] = None
        result["next_offset"] = offset + limit if len(timeline) > offset + limit else None
        result["total_basis"] = "bounded merged timeline; not a complete-market lifecycle"
        result["canonical_gift_id"] = str(gift_id)
        result["mappings"] = [serialize(e) for e in evidence]
        result["disappearance_is_sale"] = False
        return result

    async def cross_market(as_of: AwareDatetime | None, offset: int, limit: int, fresh_only: bool):
        at = cutoff(as_of)
        async with sessions.begin() as session:
            await readonly(session)
            quotes = await asks(session, at, multi_source_only=True)
        values = spreads(
            quotes, at, settings.analytics_stale_seconds, settings.analytics_max_skew_seconds
        )
        if fresh_only:
            values = [v for v in values if v["status"] == "OBSERVED_SAME_GIFT_SPREAD"]
        return page(values, offset, limit, at)

    @routes.get("/cross-market/same-gift")
    async def same_gift(
        as_of: AwareDatetime | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ):
        return await cross_market(as_of, offset, limit, False)

    @routes.get("/cross-market/spreads")
    async def cross_spreads(
        as_of: AwareDatetime | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        fresh_only: bool = True,
    ):
        return await cross_market(as_of, offset, limit, fresh_only)

    @routes.get("/comparables/{gift_id}")
    async def comparable(
        gift_id: UUID,
        currency: str = Query("TON", pattern="^(TON|XTR)$"),
        as_of: AwareDatetime | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(6, ge=1, le=6),
    ):
        at = cutoff(as_of)
        async with sessions.begin() as session:
            await readonly(session)
            target_quotes = await asks(session, at, gift_id)
            collections = {q.collection_id for q in target_quotes}
            quotes = (
                await asks(session, at, collection_id=next(iter(collections)))
                if len(collections) == 1
                else []
            )
        targets = [
            q
            for q in quotes
            if q.gift_id == gift_id and q.currency == currency and q.identity_status == CONFIRMED
        ]
        if not targets:
            raise HTTPException(404, detail="confirmed_target_ask_unavailable_at_cutoff")
        target = min(targets, key=lambda q: q.price)
        return page(
            comparable_levels(
                target,
                quotes,
                at,
                settings.analytics_stale_seconds,
                settings.analytics_max_skew_seconds,
            ),
            offset,
            limit,
            at,
        )

    return routes
