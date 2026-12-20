"""GET-only bounded transaction-truth views; no marketplace calls or history writes."""

import asyncio
import re
from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import aliased

from app.analytics.models import AttributeFact, Dataset, Kind, QuoteFact, ScanFact
from app.config import Settings
from app.domain import utcnow
from app.models import (
    CollectionAlias,
    CollectionSnapshot,
    Gift,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    ProviderReportedLastSaleRow,
    ProviderValueSnapshot,
)
from app.sales.lifecycle import reconstruct
from app.sales.metrics import attribute_premiums, executable_value, liquidity
from app.sales.models import OfficialSaleFact, OwnerFact, ProviderFact, SalePolicy, SalesDataset
from app.status_cache import StatusCache, StatusReadUnavailable
from app.value_info.coverage import coverage

Scope = Annotated[str, Query(pattern=r"^[1-9][0-9]*$", max_length=64)]


def cutoff(as_of: datetime | None) -> datetime:
    at = as_of or utcnow()
    if at > utcnow():
        raise HTTPException(422, "future_as_of_not_supported")
    return at


async def load_data(
    session, collection_id: str, currency: str, at: datetime, max_rows: int
) -> SalesDataset:
    """Keep transitions and the frozen first post-baseline prediction observation."""
    from app.models import OfficialSaleEvidence, OwnerObservation

    provider_baselines = (
        select(
            ProviderValueSnapshot.gift_id,
            func.min(
                func.greatest(
                    ProviderValueSnapshot.observed_at,
                    ProviderValueSnapshot.ingested_at,
                )
            ).label("first_known_at"),
        )
        .join(Gift, Gift.id == ProviderValueSnapshot.gift_id)
        .where(
            Gift.collection_id == collection_id,
            ProviderValueSnapshot.observed_at <= at,
            ProviderValueSnapshot.ingested_at <= at,
        )
        .group_by(ProviderValueSnapshot.gift_id)
        .subquery()
    )
    post_baseline_rank = (
        select(
            ListingSnapshot.id,
            func.row_number()
            .over(
                partition_by=ListingSnapshot.listing_id,
                order_by=(
                    func.greatest(ListingSnapshot.observed_at, ListingSnapshot.ingested_at),
                    ListingSnapshot.observed_at,
                    ListingSnapshot.ingested_at,
                    ListingSnapshot.id,
                ),
            )
            .label("rn"),
        )
        .join(Listing, Listing.id == ListingSnapshot.listing_id)
        .join(
            provider_baselines,
            provider_baselines.c.gift_id == Listing.gift_id,
        )
        .where(
            Listing.collection_id == collection_id,
            ListingSnapshot.currency == currency,
            ListingSnapshot.status == "listed",
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
            func.greatest(ListingSnapshot.observed_at, ListingSnapshot.ingested_at)
            >= provider_baselines.c.first_known_at,
        )
        .subquery()
    )
    ranked = (
        select(
            ListingSnapshot.id,
            func.row_number()
            .over(
                partition_by=ListingSnapshot.listing_id,
                order_by=(
                    ListingSnapshot.observed_at,
                    ListingSnapshot.ingested_at,
                ),
            )
            .label("first_rank"),
            func.row_number()
            .over(
                partition_by=ListingSnapshot.listing_id,
                order_by=(
                    ListingSnapshot.observed_at.desc(),
                    ListingSnapshot.ingested_at.desc(),
                ),
            )
            .label("last_rank"),
            func.lag(ListingSnapshot.status)
            .over(
                partition_by=ListingSnapshot.listing_id,
                order_by=(
                    ListingSnapshot.observed_at,
                    ListingSnapshot.ingested_at,
                ),
            )
            .label("previous_status"),
            func.lag(ListingSnapshot.price)
            .over(
                partition_by=ListingSnapshot.listing_id,
                order_by=(
                    ListingSnapshot.observed_at,
                    ListingSnapshot.ingested_at,
                ),
            )
            .label("previous_price"),
            ListingSnapshot.status,
            ListingSnapshot.price,
        )
        .join(Listing, Listing.id == ListingSnapshot.listing_id)
        .where(
            Listing.collection_id == collection_id,
            ListingSnapshot.currency == currency,
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
        )
        .subquery()
    )
    ids = select(ranked.c.id).where(
        or_(
            ranked.c.first_rank == 1,
            ranked.c.last_rank <= 2,
            ranked.c.status.is_distinct_from(ranked.c.previous_status),
            ranked.c.price.is_distinct_from(ranked.c.previous_price),
            ranked.c.id.in_(select(post_baseline_rank.c.id).where(post_baseline_rank.c.rn == 1)),
        )
    )
    rows = (
        await session.execute(
            select(ListingSnapshot, Listing, Gift)
            .join(
                Listing,
                Listing.id == ListingSnapshot.listing_id,
            )
            .join(Gift, Gift.id == Listing.gift_id)
            .where(ListingSnapshot.id.in_(ids))
            .order_by(
                ListingSnapshot.observed_at,
                ListingSnapshot.id,
            )
            .limit(max_rows + 1)
        )
    ).all()
    if len(rows) > max_rows:
        raise ValueError("sales_capacity_exceeded")
    mappings = (
        await session.scalars(
            select(CollectionAlias).where(
                CollectionAlias.collection_id == collection_id,
                CollectionAlias.created_at <= at,
            )
        )
    ).all()
    mapping_index = {(m.source, m.source_collection_id): m for m in mappings}
    quotes = []
    for snapshot, listing, gift in rows:
        evidence = snapshot.provenance or {}
        mapping = mapping_index.get((listing.source, evidence.get("source_collection_id", "")))
        verified = bool(mapping and mapping.mapping_evidence == evidence.get("mapping_evidence"))
        verified_at = max(snapshot.observed_at, snapshot.ingested_at)
        if verified and mapping:
            verified_at = max(verified_at, mapping.created_at)
        if (
            listing.source == "telegram"
            and snapshot.listing_url
            and re.fullmatch(
                r"https://t\.me/nft/[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*",
                snapshot.listing_url,
            )
        ):
            verified = True
        quotes.append(
            QuoteFact(
                snapshot_id=str(snapshot.id),
                listing_id=str(listing.id),
                source_listing_id=listing.source_listing_id,
                gift_id=str(gift.id),
                collection_id=collection_id,
                number=gift.number,
                source=listing.source,
                currency=snapshot.currency,
                status=snapshot.status,
                price=snapshot.price,
                observed_at=snapshot.observed_at,
                ingested_at=snapshot.ingested_at,
                listed_at=snapshot.listed_at,
                run_id=str(snapshot.run_id),
                identity_verified=verified,
                identity_verified_at=verified_at if verified else None,
            )
        )
    gifts = [g.id for _, _, g in rows]
    attribute_rank = (
        select(
            GiftAttribute.id,
            func.row_number()
            .over(
                partition_by=(GiftAttribute.gift_id, GiftAttribute.source, GiftAttribute.kind),
                order_by=(GiftAttribute.observed_at, GiftAttribute.ingested_at),
            )
            .label("first_rank"),
            func.lag(GiftAttribute.name)
            .over(
                partition_by=(GiftAttribute.gift_id, GiftAttribute.source, GiftAttribute.kind),
                order_by=(GiftAttribute.observed_at, GiftAttribute.ingested_at),
            )
            .label("previous_name"),
            GiftAttribute.name,
        )
        .where(
            GiftAttribute.gift_id.in_(gifts),
            GiftAttribute.observed_at <= at,
            GiftAttribute.ingested_at <= at,
        )
        .subquery()
    )
    attribute_ids = select(attribute_rank.c.id).where(
        or_(
            attribute_rank.c.first_rank == 1,
            attribute_rank.c.name.is_distinct_from(attribute_rank.c.previous_name),
        )
    )
    attrs = (
        await session.scalars(
            select(GiftAttribute)
            .where(
                GiftAttribute.id.in_(attribute_ids),
            )
            .order_by(GiftAttribute.observed_at, GiftAttribute.id)
            .limit(max_rows + 1)
        )
    ).all()
    scans = (
        await session.scalars(
            select(CollectionSnapshot)
            .where(
                CollectionSnapshot.collection_id == collection_id,
                CollectionSnapshot.currency.in_((currency, "NONE")),
                CollectionSnapshot.observed_at <= at,
                CollectionSnapshot.ingested_at <= at,
            )
            .order_by(CollectionSnapshot.observed_at)
            .limit(max_rows + 1)
        )
    ).all()
    sales = (
        await session.scalars(
            select(OfficialSaleEvidence)
            .join(
                Gift,
                Gift.id == OfficialSaleEvidence.gift_id,
            )
            .where(
                Gift.collection_id == collection_id,
                OfficialSaleEvidence.observed_at <= at,
                OfficialSaleEvidence.ingested_at <= at,
                OfficialSaleEvidence.event_at <= at,
                OfficialSaleEvidence.classification == "CONFIRMED_OFFICIAL_SALE",
            )
            .order_by(OfficialSaleEvidence.event_at)
            .limit(max_rows + 1)
        )
    ).all()
    owners = (
        await session.scalars(
            select(OwnerObservation)
            .where(
                OwnerObservation.collection_id == collection_id,
                OwnerObservation.observed_at <= at,
                OwnerObservation.ingested_at <= at,
            )
            .order_by(OwnerObservation.observed_at)
            .limit(max_rows + 1)
        )
    ).all()
    values = (
        await session.execute(
            select(ProviderValueSnapshot, ProviderReportedLastSaleRow)
            .join(
                Gift,
                Gift.id == ProviderValueSnapshot.gift_id,
            )
            .outerjoin(
                ProviderReportedLastSaleRow,
                ProviderReportedLastSaleRow.id == ProviderValueSnapshot.reported_sale_id,
            )
            .where(
                Gift.collection_id == collection_id,
                ProviderValueSnapshot.observed_at <= at,
                ProviderValueSnapshot.ingested_at <= at,
            )
            .order_by(ProviderValueSnapshot.observed_at)
            .limit(max_rows + 1)
        )
    ).all()
    if any(len(items) > max_rows for items in (attrs, scans, sales, owners, values)):
        raise ValueError("sales_capacity_exceeded")
    return SalesDataset(
        analytics=Dataset(
            quotes=tuple(quotes),
            attributes=tuple(
                AttributeFact(
                    gift_id=str(a.gift_id),
                    source=a.source,
                    kind=cast(Kind, a.kind),
                    name=a.name,
                    rarity_permille=a.rarity_permille,
                    observed_at=a.observed_at,
                    ingested_at=a.ingested_at,
                )
                for a in attrs
                if a.kind in ("model", "backdrop", "symbol")
            ),
            scans=tuple(
                ScanFact(
                    collection_id=s.collection_id,
                    source=s.source,
                    currency=s.currency,
                    run_id=str(s.run_id),
                    observed_at=s.observed_at,
                    ingested_at=s.ingested_at,
                    complete=s.complete,
                )
                for s in scans
            ),
        ),
        sales=tuple(
            OfficialSaleFact(
                id=str(s.id),
                gift_id=str(s.gift_id),
                collection_id=collection_id,
                event_at=s.event_at,
                observed_at=s.observed_at,
                ingested_at=s.ingested_at,
                currency=s.currency,
                price_minor=s.price_minor,
                venue=s.venue,
                provenance={**s.evidence, "baseline_snapshot_id": str(s.baseline_snapshot_id)},
            )
            for s in sales
        ),
        owners=tuple(
            OwnerFact(
                id=str(o.id),
                gift_id=str(o.gift_id),
                slug=o.telegram_slug,
                observed_at=o.observed_at,
                ingested_at=o.ingested_at,
                owner_changed=o.owner_changed,
                attributes=tuple(o.attributes),
            )
            for o in owners
        ),
        values=tuple(
            ProviderFact(
                id=str(v.id),
                gift_id=str(v.gift_id),
                collection_id=collection_id,
                observed_at=v.observed_at,
                ingested_at=v.ingested_at,
                currency=v.currency,
                estimates=v.estimates,
                reported_sale_event_at=s.occurred_at if s else None,
                reported_sale_price_minor=v.reported_sale_quote_minor,
            )
            for v, s in values
        ),
    )


def router(sessions, settings: Settings) -> APIRouter:
    routes = APIRouter(prefix="/sales", tags=["read-only transaction truth"])
    policy = SalePolicy(stale_after_seconds=settings.analytics_stale_seconds)

    async def calculate(collection_id: str, currency: str, at: datetime, mode: str):
        if currency not in ("TON", "XTR"):
            raise HTTPException(422, "native_currency_must_be_TON_or_XTR")
        try:
            async with (
                asyncio.timeout(settings.analytics_timeout_seconds),
                sessions.begin() as session,
            ):
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                data = await load_data(
                    session, collection_id, currency, at, settings.analytics_max_rows
                )
            if mode == "lifecycles":
                return await asyncio.to_thread(reconstruct, data, at, policy)
            if mode == "executable":
                result = await asyncio.to_thread(executable_value, data, at, currency, policy)
                result["attribute_premiums"] = await asyncio.to_thread(
                    attribute_premiums,
                    data,
                    at,
                    currency,
                    policy,
                )
                return result
            if mode == "model":
                from app.sales.research import from_sales_data, model_status

                research_data = await asyncio.to_thread(from_sales_data, data, at)
                return await asyncio.to_thread(
                    model_status, research_data, collection_id, currency, at
                )
            return await asyncio.to_thread(liquidity, data, at, policy)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "sales_read_model_unavailable") from None

    async def load_status(as_of: AwareDatetime | None = None, *, background: bool = False):
        from app.models import OfficialSaleEvidence, OwnerObservation

        at = cutoff(as_of)
        try:
            async with asyncio.timeout(60 if background else 10), sessions.begin() as session:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                counts = {}
                await session.execute(text("SET LOCAL work_mem = '64MB'"))
                for name, model in (
                    ("confirmed_sales_count", OfficialSaleEvidence),
                    ("historical_last_sale_claims", ProviderReportedLastSaleRow),
                    ("provider_observations", ProviderValueSnapshot),
                    ("owner_observations", OwnerObservation),
                ):
                    count_query = (
                        select(func.count())
                        .select_from(model)
                        .where(
                            model.observed_at <= at,
                            model.ingested_at <= at,
                        )
                    )
                    if model is OfficialSaleEvidence:
                        count_query = count_query.where(
                            OfficialSaleEvidence.classification == "CONFIRMED_OFFICIAL_SALE",
                            OfficialSaleEvidence.event_at <= at,
                        )
                    counts[name] = await session.scalar(count_query)
                latest = await session.scalar(
                    select(func.max(ProviderValueSnapshot.observed_at)).where(
                        ProviderValueSnapshot.observed_at <= at,
                        ProviderValueSnapshot.ingested_at <= at,
                    )
                )
                any_complete = await session.scalar(
                    select(CollectionSnapshot.run_id)
                    .where(
                        CollectionSnapshot.complete.is_(True),
                        CollectionSnapshot.observed_at <= at,
                        CollectionSnapshot.ingested_at <= at,
                    )
                    .limit(1)
                )
                if any_complete is None:
                    # Complete-scan evidence is required by both existing metrics.
                    # With none visible, scanning all listing history cannot qualify.
                    ambiguous = relisted = 0
                else:
                    complete = (
                        select(CollectionSnapshot.id)
                        .where(
                            CollectionSnapshot.run_id == ListingSnapshot.run_id,
                            CollectionSnapshot.source == Listing.source,
                            CollectionSnapshot.collection_id == Listing.collection_id,
                            CollectionSnapshot.currency.in_((ListingSnapshot.currency, "NONE")),
                            CollectionSnapshot.complete.is_(True),
                            CollectionSnapshot.observed_at <= at,
                            CollectionSnapshot.ingested_at <= at,
                        )
                        .exists()
                    )
                    # Only listings with a causally visible complete-scan missing
                    # observation can be ambiguous or relisted. Partial scans never
                    # qualify. Restrict BEFORE ranking their entire retained history.
                    missing_candidates = (
                        select(ListingSnapshot.listing_id)
                        .join(Listing, Listing.id == ListingSnapshot.listing_id)
                        .where(
                            ListingSnapshot.status == "missing_unconfirmed",
                            ListingSnapshot.observed_at <= at,
                            ListingSnapshot.ingested_at <= at,
                            complete,
                        )
                    )
                    ranking = (
                        select(
                            ListingSnapshot.id,
                            ListingSnapshot.status,
                            func.row_number()
                            .over(
                                partition_by=ListingSnapshot.listing_id,
                                order_by=(
                                    ListingSnapshot.observed_at.desc(),
                                    ListingSnapshot.ingested_at.desc(),
                                ),
                            )
                            .label("rn"),
                        )
                        .where(
                            ListingSnapshot.observed_at <= at,
                            ListingSnapshot.ingested_at <= at,
                            ListingSnapshot.listing_id.in_(missing_candidates),
                        )
                        .subquery()
                    )
                    ambiguous = await session.scalar(
                        select(func.count())
                        .select_from(ranking)
                        .join(ListingSnapshot, ListingSnapshot.id == ranking.c.id)
                        .join(Listing, Listing.id == ListingSnapshot.listing_id)
                        .where(
                            ranking.c.rn == 1,
                            ranking.c.status == "missing_unconfirmed",
                            complete,
                        )
                    )
                    prior = aliased(ListingSnapshot)
                    prior_scan = aliased(CollectionSnapshot)
                    prior_missing = (
                        select(prior.id)
                        .join(
                            prior_scan,
                            prior_scan.run_id == prior.run_id,
                        )
                        .where(
                            prior.listing_id == ListingSnapshot.listing_id,
                            prior.status == "missing_unconfirmed",
                            prior.observed_at < ListingSnapshot.observed_at,
                            prior.observed_at <= at,
                            prior.ingested_at <= at,
                            prior_scan.source == Listing.source,
                            prior_scan.collection_id == Listing.collection_id,
                            prior_scan.currency.in_((ListingSnapshot.currency, "NONE")),
                            prior_scan.complete.is_(True),
                            prior_scan.observed_at <= at,
                            prior_scan.ingested_at <= at,
                        )
                        .exists()
                    )
                    relisted = await session.scalar(
                        select(func.count())
                        .select_from(ranking)
                        .join(
                            ListingSnapshot,
                            ListingSnapshot.id == ranking.c.id,
                        )
                        .join(Listing, Listing.id == ListingSnapshot.listing_id)
                        .where(
                            ranking.c.rn == 1,
                            ranking.c.status == "listed",
                            prior_missing,
                        )
                    )
                watch_coverage = await coverage(session, at)
                research_state = await stored_research(session, at, settings)
            return {
                "as_of": at,
                **counts,
                "confirmed_listing_executions": 0,
                "ambiguous_delistings": ambiguous,
                "relisted_listings": relisted,
                "median_time_to_sale_seconds": None,
                "sale_model": research_state["model_status"],
                "sales_research": research_state,
                "coverage": watch_coverage,
                "latest_provider_observed_at": latest,
                "provider_data_age_seconds": (at - latest).total_seconds() if latest else None,
                "trading_enabled": False,
                "market_volume": None,
                "complete": False,
                "limitations": [
                    "historical_claim_not_new_live_sale",
                    "native_receipts_unavailable",
                    "cohort_relisting_and_duration_metrics_require_collection_scope",
                ],
            }
        except Exception:
            raise HTTPException(503, "sales_status_unavailable") from None

    status_cache = StatusCache(ttl_seconds=120, load_timeout_seconds=60, refresh_ahead_seconds=60)

    @routes.get("/status")
    async def status(as_of: AwareDatetime | None = None):
        if as_of is not None:
            return await load_status(as_of)
        try:
            return await status_cache.get(lambda at: load_status(at, background=True))
        except StatusReadUnavailable:
            raise HTTPException(503, "status_read_model_unavailable") from None

    @routes.get("/recent")
    async def recent(as_of: AwareDatetime | None = None, limit: int = Query(50, ge=1, le=500)):
        from app.models import OfficialSaleEvidence

        at = cutoff(as_of)
        try:
            async with asyncio.timeout(10), sessions.begin() as session:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                rows = (
                    await session.scalars(
                        select(OfficialSaleEvidence)
                        .where(
                            OfficialSaleEvidence.observed_at <= at,
                            OfficialSaleEvidence.ingested_at <= at,
                            OfficialSaleEvidence.event_at <= at,
                            OfficialSaleEvidence.classification == "CONFIRMED_OFFICIAL_SALE",
                        )
                        .order_by(OfficialSaleEvidence.event_at.desc())
                        .limit(limit)
                    )
                ).all()
            return {
                "as_of": at,
                "coverage": "observed_only_partial",
                "items": [
                    {
                        "id": s.id,
                        "gift_id": s.gift_id,
                        "event_at": s.event_at,
                        "observed_at": s.observed_at,
                        "ingested_at": s.ingested_at,
                        "classification": s.classification,
                        "venue": s.venue,
                        "currency": s.currency,
                        "price_minor": s.price_minor,
                        "unit": "provider_fiat_minor_units",
                        "native_execution_price": None,
                        "native_execution_currency": None,
                        "provider_snapshot_id": s.provider_snapshot_id,
                        "baseline_snapshot_id": s.baseline_snapshot_id,
                    }
                    for s in rows
                ],
            }
        except Exception:
            raise HTTPException(503, "sales_recent_unavailable") from None

    @routes.get("/lifecycles")
    async def lifecycles(
        collection_id: Scope,
        currency: str = "TON",
        as_of: AwareDatetime | None = None,
        limit: int = Query(100, ge=1, le=500),
    ):
        at = cutoff(as_of)
        items = await calculate(collection_id, currency, at, "lifecycles")
        return {
            "as_of": at,
            "items": items[:limit],
            "observed_count": len(items),
            "truncated": len(items) > limit,
            "complete": False,
        }

    @routes.get("/liquidity")
    async def liquidity_view(
        collection_id: Scope, currency: str = "TON", as_of: AwareDatetime | None = None
    ):
        return await calculate(collection_id, currency, cutoff(as_of), "liquidity")

    @routes.get("/executable-value")
    async def executable_view(
        collection_id: Scope, currency: str = "TON", as_of: AwareDatetime | None = None
    ):
        return await calculate(collection_id, currency, cutoff(as_of), "executable")

    @routes.get("/model-status")
    async def model_status_view(
        collection_id: Scope, currency: str = "TON", as_of: AwareDatetime | None = None
    ):
        return await calculate(collection_id, currency, cutoff(as_of), "model")

    @routes.get("/research-status")
    async def research_status(as_of: AwareDatetime | None = None):
        at = cutoff(as_of)
        try:
            async with sessions.begin() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                return await stored_research(session, at, settings)
        except Exception:
            raise HTTPException(503, "sales_research_status_unavailable") from None

    return routes


async def stored_research(session, at: datetime, cfg: Settings) -> dict:
    from app.models import SaleResearchArtifact

    last = await session.scalar(
        select(SaleResearchArtifact)
        .where(
            SaleResearchArtifact.scope == "worker",
            SaleResearchArtifact.observed_at <= at,
            SaleResearchArtifact.ingested_at <= at,
        )
        .order_by(SaleResearchArtifact.observed_at.desc())
        .limit(1)
    )
    age = (at - last.ingested_at).total_seconds() if last else None
    states = last.payload.get("scopes", []) if last else []
    statuses = {s.get("status") for s in states}
    status = "INSUFFICIENT_HISTORY"
    if "SHADOW_VALIDATED" in statuses:
        status = "SHADOW_VALIDATED"
    elif "EXPERIMENTAL" in statuses:
        status = "EXPERIMENTAL"
    elif statuses and not statuses <= {"INSUFFICIENT_HISTORY"}:
        status = "UNAVAILABLE"
    stale = age is None or age > cfg.sales_research_interval_seconds * 2 + 180
    if stale and last is not None:
        status = "STALE_RESEARCH"
    return {
        "enabled": cfg.sales_research_enabled,
        "state": last.status if last else "NOT_STARTED",
        "model_status": status,
        "last_completed_at": last.ingested_at if last else None,
        "data_age_seconds": age,
        "stale": stale,
        "scopes": states,
        "scope_capacity_reached": last.payload.get("scope_capacity_reached", False)
        if last
        else False,
        "training_triggered_by_get": False,
        "predictive_model_deployed": False,
        "marketplace_calls": 0,
        "trading_enabled": False,
        "basis": "stored_shadow_scope_audit_not_per_listing_forecast",
    }
