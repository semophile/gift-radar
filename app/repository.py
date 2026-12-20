from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median
from typing import cast
from uuid import UUID, uuid5

from sqlalchemy import (
    BigInteger,
    DateTime,
    Row,
    String,
    Uuid,
    any_,
    func,
    or_,
    select,
    text,
    true,
    union_all,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.analytics.models import (
    AnalyticsCapacityError,
    AttributeFact,
    Currency,
    Dataset,
    Kind,
    QuoteFact,
    ScanFact,
)
from app.config import MarketScope
from app.domain import Collection, ListingBatch, ListingObservation, utcnow
from app.models import (
    CollectionAlias,
    CollectionRow,
    CollectionSnapshot,
    CollectorRun,
    CollectorState,
    Gift,
    GiftAlias,
    GiftAttribute,
    LearningArtifact,
    Listing,
    ListingSnapshot,
    Marketplace,
    PaperOrder,
    PaperPosition,
    PaperTrade,
    ResearchArtifact,
    Signal,
    SimulationArtifact,
    StrategyRun,
    SystemEvent,
)
from app.research.models import ResearchResult
from app.simulation.models import BacktestResult, StoredResult


class TelegramIdentityConflict(ValueError):
    """Public collectible identity only; never a request/owner/credential dump."""

    def __init__(self, gift: Gift, identity):
        super().__init__("Conflicting Telegram identity")
        self.source_gift_id = identity.source_gift_id
        self.details = {
            "code": "telegram_identity_conflict",
            "canonical_gift_id": str(gift.id),
            "collection_id": identity.collection_id,
            "number": identity.number,
            "source_gift_id": identity.source_gift_id,
            "stored_native_id": gift.telegram_gift_id,
            "observed_native_id": identity.gift_id,
            "slug_matches": bool(
                identity.telegram_slug and identity.telegram_slug.lower() == gift.telegram_slug
            ),
        }


async def verified_settings(session: AsyncSession, settings):
    """Only durable verified aliases expand scopes; catalogue names never create mappings."""
    from app.config import Settings

    aliases = (
        await session.execute(
            select(CollectionAlias, CollectionRow.name).join(
                CollectionRow, CollectionRow.id == CollectionAlias.collection_id
            )
        )
    ).all()
    values = {}
    for source in ("portals", "tonnel", "getgems"):
        scopes = {s.collection_id: s for s in settings.market_scopes(source)}
        for alias, name in aliases:
            if alias.source != source:
                continue
            prefix = None
            if source == "getgems":
                slugs = (
                    await session.scalars(
                        select(Gift.telegram_slug).where(
                            Gift.collection_id == alias.collection_id,
                            Gift.collection_verified.is_(True),
                            Gift.telegram_slug.is_not(None),
                        )
                    )
                ).all()
                prefixes = {s.rsplit("-", 1)[0] for s in slugs if s}
                if len(prefixes) != 1:
                    continue
                prefix = prefixes.pop()
            scope = MarketScope(
                collection_id=alias.collection_id,
                source_collection_id=alias.source_collection_id,
                name=name,
                mapping_evidence=alias.mapping_evidence,
                telegram_slug_prefix=prefix,
            )
            if (
                scope.collection_id in scopes
                and scopes[scope.collection_id].source_collection_id != scope.source_collection_id
            ):
                raise ValueError("verified_scope_conflict")
            scopes[scope.collection_id] = scope
        values[f"{source}_collections"] = list(scopes.values())
    ids = sorted(set(settings.telegram_collection_ids) | {int(a.collection_id) for a, _ in aliases})
    return Settings.model_validate(
        {**settings.model_dump(), **values, "telegram_collection_ids": ids}
    )


async def persist_market_evidence(session: AsyncSession, items: list[dict]) -> int:
    """Deduplicate provider events while preserving their first knowledge clock."""
    from app.models import MarketplaceEvidence

    count = 0
    for item in items:
        result = await session.execute(
            insert(MarketplaceEvidence)
            .values(**item)
            .on_conflict_do_nothing(index_elements=["source", "kind", "record_key"])
            .returning(MarketplaceEvidence.id)
        )
        count += result.scalar_one_or_none() is not None
    return count


async def save_market_checkpoint(
    session: AsyncSession, source: str, scope: str, state: dict, at: datetime
):
    from app.models import MarketplaceCheckpoint

    await session.execute(
        insert(MarketplaceCheckpoint)
        .values(
            source=source,
            scope=scope,
            observed_at=at,
            state=state,
        )
        .on_conflict_do_update(
            index_elements=["source", "scope"],
            set_={
                "observed_at": at,
                "state": state,
            },
        )
    )


async def recover_interrupted_runs(session: AsyncSession, source: str) -> int:
    # Caller must own the source advisory lock before declaring any run abandoned.
    records = (
        await session.scalars(
            select(CollectorRun).where(
                CollectorRun.source == source, CollectorRun.status == "running"
            )
        )
    ).all()
    for record in records:
        record.status, record.error_code, record.ended_at = (
            "failed",
            "collector_interrupted",
            utcnow(),
        )
        session.add(
            SystemEvent(
                source=source,
                observed_at=utcnow(),
                kind="collector_recovered",
                details={"code": "collector_interrupted", "run_id": str(record.id)},
            )
        )
    return len(records)


async def source_cooldown_until(session: AsyncSession, source: str, at: datetime | None = None):
    at = at or utcnow()
    return await session.scalar(
        select(
            func.max(sql_cast(SystemEvent.details["until"].as_string(), DateTime(timezone=True)))
        ).where(
            SystemEvent.source == source,
            SystemEvent.kind == "source_cooldown",
            SystemEvent.observed_at <= at,
            SystemEvent.ingested_at <= at,
        )
    )


async def persist_cooldown(session: AsyncSession, source: str, remaining: float):
    if remaining > 0:
        now = utcnow()
        session.add(
            SystemEvent(
                source=source,
                kind="source_cooldown",
                observed_at=now,
                details={
                    "code": "read_rate_limit",
                    "until": (now + timedelta(seconds=remaining)).isoformat(),
                },
            )
        )


async def heartbeat(
    session: AsyncSession,
    source: str,
    owner: UUID,
    state: str,
    interval: float,
    error: str | None = None,
    claim=False,
):
    statement = insert(CollectorState).values(
        source=source,
        owner_id=owner,
        heartbeat_at=utcnow(),
        state=state,
        interval_seconds=Decimal(str(interval)),
        error_code=error,
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[CollectorState.source],
            set_={
                "owner_id": owner,
                "heartbeat_at": statement.excluded.heartbeat_at,
                "state": state,
                "interval_seconds": statement.excluded.interval_seconds,
                "error_code": error,
            },
            where=None if claim else CollectorState.owner_id == owner,
        )
    )


async def put_catalogue(session: AsyncSession, source: str, collections: list[Collection]):
    await session.execute(
        insert(Marketplace).values(id=source, name=source).on_conflict_do_nothing()
    )
    for collection in collections:
        await session.execute(
            insert(CollectionRow)
            .values(id=collection.id, name=collection.name)
            .on_conflict_do_nothing()
        )


async def put_collection_mappings(session: AsyncSession, source: str, scopes: list[MarketScope]):
    await session.execute(text("SELECT pg_advisory_xact_lock(719304112)"))
    for scope in scopes:
        existing = await session.scalar(
            select(CollectionAlias).where(
                CollectionAlias.source == source,
                CollectionAlias.source_collection_id == scope.source_collection_id,
            )
        )
        if existing is not None:
            if existing.collection_id != scope.collection_id:
                raise ValueError("Collection mapping conflict; explicit reconciliation required")
            continue
        session.add(
            CollectionAlias(
                source=source,
                source_collection_id=scope.source_collection_id,
                collection_id=scope.collection_id,
                mapping_evidence=scope.mapping_evidence,
            )
        )
    await session.flush()


def depth_metrics(prices: list[Decimal]) -> dict:
    ordered = sorted(prices)
    if not ordered:
        return {"listed_count": 0, "floor": None}
    floor = ordered[0]
    return {
        "listed_count": len(ordered),
        "floor": str(floor),
        "median_top_5": str(median(ordered[:5])),
        "median_top_10": str(median(ordered[:10])),
        **{
            f"market_depth_{pct}pct": sum(p <= floor * (1 + Decimal(pct) / 100) for p in ordered)
            for pct in (1, 2, 5, 10)
        },
        # Unknown sales/volume/offers deliberately absent, never fabricated zero.
    }


async def persist_batch(session: AsyncSession, batch: ListingBatch, run_id: UUID) -> dict[str, int]:
    """Caller owns transaction. Serialize small Phase-1 ingestion across workers.

    Snapshot identity = listing + observation time. Replaying a batch is idempotent.
    Absence is only inferred after an exhaustive, newer collection scan, never a sale.
    """
    await session.execute(text("SELECT pg_advisory_xact_lock(719304112)"))
    counts = {"seen": len(batch.listings), "created": 0, "updated": 0}
    await put_catalogue(
        session,
        batch.source,
        [
            Collection(
                id=batch.collection_id,
                name=batch.listings[0].identity.collection
                if batch.listings
                else batch.collection_id,
            )
        ],
    )
    watermark = await session.scalar(
        select(func.max(CollectionSnapshot.observed_at)).where(
            CollectionSnapshot.source == batch.source,
            CollectionSnapshot.collection_id == batch.collection_id,
            CollectionSnapshot.complete.is_(True),
        )
    )
    seen_ids: set[UUID] = set()
    unique: dict[str, ListingObservation] = {}
    for item in batch.listings:
        previous = unique.get(item.source_listing_id)
        if previous is not None and previous != item:
            raise ValueError("Conflicting duplicate listing in batch")
        unique[item.source_listing_id] = item
    prices: dict[str, list[Decimal]] = defaultdict(list)
    for item in unique.values():
        identity = item.identity
        alias = await session.scalar(
            select(GiftAlias).where(
                GiftAlias.source == batch.source,
                GiftAlias.source_gift_id == identity.source_gift_id,
            )
        )
        criteria = [Gift.canonical_key == identity.canonical_key]
        if identity.telegram_slug:
            criteria.append(Gift.telegram_slug == identity.telegram_slug.lower())
        if identity.gift_id:
            criteria.append(Gift.telegram_gift_id == identity.gift_id)
        if identity.collection_verified:
            criteria.append(
                (Gift.collection_id == identity.collection_id)
                & (Gift.number == identity.number)
                & Gift.collection_verified.is_(True)
            )
        candidates = list((await session.scalars(select(Gift).where(or_(*criteria)))).all())
        if len(candidates) > 1:
            raise ValueError("Conflicting canonical identities; manual reconciliation required")
        gift = candidates[0] if candidates else None
        if alias:
            aliased = await session.get(Gift, alias.gift_id)
            if gift is not None and gift.id != alias.gift_id:
                raise ValueError("Source alias conflicts with verified identity")
            gift = aliased
        if gift is None:
            gift = Gift(
                canonical_key=identity.canonical_key,
                telegram_slug=identity.telegram_slug.lower() if identity.telegram_slug else None,
                telegram_gift_id=identity.gift_id,
                collection_id=identity.collection_id,
                number=identity.number,
                collection_verified=bool(
                    identity.collection_verified or identity.gift_id or identity.telegram_slug
                ),
            )
            session.add(gift)
            await session.flush()
        elif gift.collection_id != identity.collection_id or gift.number != identity.number:
            raise ValueError("Conflicting gift identity")
        elif (
            identity.gift_id and gift.telegram_gift_id and identity.gift_id != gift.telegram_gift_id
        ) or (
            identity.telegram_slug
            and gift.telegram_slug
            and identity.telegram_slug.lower() != gift.telegram_slug
        ):
            raise TelegramIdentityConflict(gift, identity)
        if identity.gift_id and gift.telegram_gift_id is None:
            gift.telegram_gift_id = identity.gift_id
        if identity.telegram_slug and gift.telegram_slug is None:
            gift.telegram_slug = identity.telegram_slug.lower()
        if identity.collection_verified:
            gift.collection_verified = True
        if not alias:
            session.add(
                GiftAlias(
                    source=batch.source, source_gift_id=identity.source_gift_id, gift_id=gift.id
                )
            )
        for attr in item.attributes:
            await session.execute(
                insert(GiftAttribute)
                .values(
                    gift_id=gift.id,
                    source=batch.source,
                    observed_at=item.observed_at,
                    **attr.model_dump(),
                )
                .on_conflict_do_nothing()
            )
        listing = await session.scalar(
            select(Listing).where(
                Listing.source == batch.source,
                Listing.source_listing_id == item.source_listing_id,
            )
        )
        if listing is None:
            listing = Listing(
                source=batch.source,
                source_listing_id=item.source_listing_id,
                gift_id=gift.id,
                collection_id=batch.collection_id,
                currency=item.currency,
                last_observed_at=item.observed_at,
                active=watermark is None or item.observed_at >= watermark,
            )
            session.add(listing)
            await session.flush()
            counts["created"] += 1
            if watermark is not None and item.observed_at < watermark:
                # This newly discovered identity was absent from a scan already ingested.
                # Preserve both the late historical fact and the later absence evidence.
                session.add(
                    ListingSnapshot(
                        listing_id=listing.id,
                        run_id=run_id,
                        status="missing_unconfirmed",
                        currency=item.currency,
                        observed_at=watermark,
                    )
                )
                listing.last_observed_at = watermark
                counts["updated"] += 1
        elif listing.gift_id != gift.id or listing.currency != item.currency:
            raise ValueError("Source listing ID was reused inconsistently")
        elif item.observed_at > listing.last_observed_at:
            listing.last_observed_at = item.observed_at
            listing.active = True
        seen_ids.add(listing.id)
        result = await session.execute(
            insert(ListingSnapshot)
            .values(
                listing_id=listing.id,
                run_id=run_id,
                status="listed",
                currency=item.currency,
                observed_at=item.observed_at,
                raw_price=item.raw_price,
                price=item.price,
                price_ton=item.price_ton,
                price_usd=item.price_usd,
                seller=item.seller,
                listed_at=item.listed_at,
                listing_url=item.listing_url,
                provenance=item.provenance,
            )
            .on_conflict_do_nothing()
            .returning(ListingSnapshot.id)
        )
        if result.scalar_one_or_none():
            counts["updated"] += 1
        else:
            existing = await session.scalar(
                select(ListingSnapshot).where(
                    ListingSnapshot.listing_id == listing.id,
                    ListingSnapshot.observed_at == item.observed_at,
                )
            )
            if existing is None or (
                existing.status != "listed"
                or existing.price != item.price
                or existing.raw_price != item.raw_price
                or existing.seller != item.seller
                or existing.price_ton != item.price_ton
                or existing.price_usd != item.price_usd
                or existing.provenance != item.provenance
            ):
                raise ValueError("Conflicting historical observation; refusing overwrite")
        prices[item.currency].append(item.price)
    if batch.complete and (watermark is None or batch.observed_at > watermark):
        missing = (
            await session.scalars(
                select(Listing).where(
                    Listing.source == batch.source,
                    Listing.collection_id == batch.collection_id,
                    Listing.active.is_(True),
                    Listing.last_observed_at < batch.observed_at,
                )
            )
        ).all()
        for listing in missing:
            if listing.id in seen_ids:
                continue
            session.add(
                ListingSnapshot(
                    listing_id=listing.id,
                    run_id=run_id,
                    status="missing_unconfirmed",
                    currency=listing.currency,
                    observed_at=batch.observed_at,
                )
            )
            listing.active = False
            listing.last_observed_at = batch.observed_at
            counts["updated"] += 1
    for currency, values in (prices or {"NONE": []}).items():
        await session.execute(
            insert(CollectionSnapshot)
            .values(
                source=batch.source,
                collection_id=batch.collection_id,
                run_id=run_id,
                currency=currency,
                observed_at=batch.observed_at,
                complete=batch.complete,
                metrics=depth_metrics(values),
                quality=batch.quality,
            )
            .on_conflict_do_nothing()
        )
    await session.flush()
    return counts


async def listings_as_of(session: AsyncSession, at: datetime) -> list[ListingSnapshot]:
    """Only facts observed AND ingested by decision time, including tombstones."""
    ranked = (
        select(
            ListingSnapshot.id,
            func.row_number()
            .over(
                partition_by=ListingSnapshot.listing_id, order_by=ListingSnapshot.observed_at.desc()
            )
            .label("rn"),
        )
        .where(ListingSnapshot.observed_at <= at, ListingSnapshot.ingested_at <= at)
        .subquery()
    )
    return list(
        (
            await session.scalars(
                select(ListingSnapshot)
                .join(ranked, ranked.c.id == ListingSnapshot.id)
                .where(ranked.c.rn == 1)
            )
        ).all()
    )


def _historical_snapshot_ids(collection_id, currency, at, start, max_rows):
    """Disjoint carry-in/window seeks, bounded to the collection before history IO."""
    columns = (ListingSnapshot.id, ListingSnapshot.observed_at, ListingSnapshot.ingested_at)
    carry = (
        select(*columns)
        .where(
            ListingSnapshot.listing_id == Listing.id,
            ListingSnapshot.currency == currency,
            ListingSnapshot.observed_at <= start,
            ListingSnapshot.ingested_at <= start,
        )
        .order_by(ListingSnapshot.observed_at.desc(), ListingSnapshot.ingested_at.desc())
        .limit(1)
        .correlate(Listing)
    )
    changed = (
        select(*columns)
        .where(
            ListingSnapshot.listing_id == Listing.id,
            ListingSnapshot.currency == currency,
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
            or_(ListingSnapshot.observed_at > start, ListingSnapshot.ingested_at > start),
        )
        .correlate(Listing)
    )
    # Carry-in has both clocks <= start; the window requires either > start.
    # These sets cannot overlap, so UNION ALL needs no DISTINCT/hash over history.
    window = union_all(carry, changed).lateral("scope_history")
    return (
        select(window.c.id)
        .select_from(Listing)
        .join(Gift, Gift.id == Listing.gift_id)
        .join(window, true())
        .where(
            Listing.collection_id == collection_id,
            window.c.observed_at <= at,
            window.c.ingested_at <= at,
        )
        # This is a capacity probe, never a returned partial history. If it
        # fits, every ID is loaded and quote order is restored below. Sorting
        # an oversized history before LIMIT only delays the required refusal.
        .limit(max_rows + 1)
    )


def _historical_attributes(gift_ids, at, max_rows):
    """All visible attribute transitions, using bounded indexed gift seeks."""
    gifts = (
        func.unnest(sql_cast(list(gift_ids), ARRAY(Uuid)))
        .table_valued("gift_id")
        .render_derived(name="history_gifts")
    )
    lookup = (
        select(GiftAttribute)
        .where(
            GiftAttribute.gift_id == gifts.c.gift_id,
            GiftAttribute.observed_at <= at,
            GiftAttribute.ingested_at <= at,
        )
        # A per-gift bound keeps the lookup correlated instead of allowing a
        # global history scan. If any gift exceeds it, the outer identical bound
        # still refuses the entire Dataset; an accepted Dataset loses no facts.
        .limit(max_rows + 1)
        .correlate(gifts)
        .lateral()
    )
    projection = aliased(GiftAttribute, lookup)
    return select(projection).select_from(gifts.join(lookup, true()))


def _analytics_row_options(snapshot=ListingSnapshot):
    return (
        load_only(
            snapshot.id,
            snapshot.listing_id,
            snapshot.run_id,
            snapshot.status,
            snapshot.currency,
            snapshot.price,
            snapshot.observed_at,
            snapshot.ingested_at,
            snapshot.listed_at,
            snapshot.listing_url,
            snapshot.provenance,
        ),
        load_only(Listing.id, Listing.source, Listing.source_listing_id, Listing.gift_id),
        load_only(Gift.id, Gift.collection_id, Gift.number),
    )


def _historical_snapshot_rows(selected_ids):
    return (
        select(ListingSnapshot, Listing, Gift)
        .join(Listing, Listing.id == ListingSnapshot.listing_id)
        .join(Gift, Gift.id == Listing.gift_id)
        .where(ListingSnapshot.id == any_(sql_cast(list(selected_ids), ARRAY(Uuid))))
        .options(*_analytics_row_options())
    )


async def analytics_data(
    session: AsyncSession,
    collection_id: str,
    currency: Currency,
    at: datetime,
    start: datetime | None = None,
    max_rows: int = 50_000,
    compact_attributes: bool = False,
    attribute_stale_after_seconds: int | None = None,
) -> Dataset:
    """Bounded immutable facts, with both clocks and baseline carry-in.

    Does not use listings.active, last_observed_at or mutable gift verification
    as historical evidence. Caller opens a repeatable-read/read-only transaction.
    """
    import re

    start = start or at
    baseline = (
        select(ListingSnapshot.id)
        .where(
            ListingSnapshot.listing_id == Listing.id,
            ListingSnapshot.currency == currency,
            ListingSnapshot.observed_at <= start,
            ListingSnapshot.ingested_at <= start,
        )
        .order_by(ListingSnapshot.observed_at.desc(), ListingSnapshot.ingested_at.desc())
        .limit(1)
        .correlate(Listing)
        .lateral()
    )
    baseline_ids = (
        select(baseline.c.id)
        .select_from(Listing)
        .join(baseline, true())
        .where(Listing.collection_id == collection_id)
    )
    # Check the bounded IDs before materializing up to max_rows wide payloads.
    # Oversized bootstrap must fail cheaply, not fetch 100001 JSON records first.
    # A point-in-time read needs only the indexed latest snapshot per listing.
    # Do not scan the full snapshot history to rediscover the same baseline IDs.
    id_statement = (
        baseline_ids.limit(max_rows + 1)
        if start == at
        else _historical_snapshot_ids(collection_id, currency, at, start, max_rows)
    )
    historical = compact_attributes and start != at
    preloaded_attributes: list[GiftAttribute] | None = None
    if historical:
        selection = (await session.execute(id_statement.add_columns(Listing.gift_id))).all()
        selected_ids = [row[0] for row in selection]
        selected_gifts = {row[1] for row in selection}
        del selection
    elif start == at:
        # Bound each collection-local latest-state seek, not its output universe.
        # Every listing is visited; no active/currency projection filters or sampling.
        point_listing_ids = list(
            (
                await session.scalars(
                    select(Listing.id).where(Listing.collection_id == collection_id)
                )
            ).all()
        )
        selected_ids = []
        for offset in range(0, len(point_listing_ids), 128):
            remaining = max_rows + 1 - len(selected_ids)
            selected_ids.extend(
                (
                    await session.scalars(
                        baseline_ids.where(
                            Listing.id
                            == any_(sql_cast(point_listing_ids[offset : offset + 128], ARRAY(Uuid)))
                        ).limit(remaining)
                    )
                ).all()
            )
            if len(selected_ids) > max_rows:
                raise AnalyticsCapacityError("analytics_capacity_exceeded")
    else:
        selected_ids = list((await session.scalars(id_statement)).all())
    if len(selected_ids) > max_rows:
        raise AnalyticsCapacityError("analytics_capacity_exceeded")
    if historical and selected_ids:
        # The same attribute-capacity contract can be checked before expensive
        # quote payload loading. All gift IDs came from the exact selected IDs
        # in this repeatable-read snapshot; no coarser market/identity proxy.
        preloaded_attributes = []
        gifts_to_read = sorted(selected_gifts)
        for offset in range(0, len(gifts_to_read), 128):
            remaining = max_rows + 1 - len(preloaded_attributes)
            preloaded_attributes.extend(
                (
                    await session.scalars(
                        _historical_attributes(
                            gifts_to_read[offset : offset + 128], at, max_rows
                        ).limit(remaining)
                    )
                ).all()
            )
            if len(preloaded_attributes) > max_rows:
                raise AnalyticsCapacityError("analytics_capacity_exceeded")
    # All paths load the same exact bounded ID set in small payload batches.
    # This avoids one large UUID lookup holding up a paper-context statement.
    rows: list[Row[tuple[ListingSnapshot, Listing, Gift]]] = []
    payload_batch_size = 128 if start == at else 512
    for offset in range(0, len(selected_ids), payload_batch_size):
        rows.extend(
            (
                await session.execute(
                    _historical_snapshot_rows(selected_ids[offset : offset + payload_batch_size])
                )
            ).all()
        )
    rows.sort(key=lambda row: (row[0].observed_at, row[0].id))
    mappings = (
        await session.scalars(
            select(CollectionAlias).where(
                CollectionAlias.collection_id == collection_id, CollectionAlias.created_at <= at
            ),
        )
    ).all()
    mapping_index = {(m.source, m.source_collection_id): m for m in mappings}
    quotes = []
    for snapshot, listing, gift in rows:
        known_at = max(snapshot.observed_at, snapshot.ingested_at)
        evidence = snapshot.provenance or {}
        route = evidence.get("source_collection_id", "")
        mapping = mapping_index.get((listing.source, route))
        verified = bool(mapping and mapping.mapping_evidence == evidence.get("mapping_evidence"))
        if mapping is not None and verified:
            known_at = max(known_at, mapping.created_at)
        # This public slug was stored with the official observation, not read from today's Gift.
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
                collection_id=gift.collection_id,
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
                identity_verified_at=known_at if verified else None,
            )
        )
    gift_ids = {gift.id for _, _, gift in rows}
    attribute_statement = select(GiftAttribute).where(
        GiftAttribute.gift_id.in_(gift_ids),
        GiftAttribute.observed_at <= at,
        GiftAttribute.ingested_at <= at,
    )
    if compact_attributes and rows and start == at:
        # Point reads can select latest attributes at their single cutoff.
        # Historical windows must retain earlier knowledge transitions: a late
        # ingestion can otherwise replace and erase an attribute needed by a
        # past frame. Use the bounded immutable fact reader for those windows.
        # Exact as-of attribute for every returned quote, including historical carry-in.
        # Learning needn't reload years of repeated attribute facts for a current forecast.
        # Reuse the already bounded quote selection. Re-running its history scan
        # inside every attribute lookup caused timeouts as history accumulated.
        points = sorted(
            {
                (gift.id, listing.source, quote.observed_at)
                for quote, listing, gift in rows
                if attribute_stale_after_seconds is None
                or (at - quote.observed_at).total_seconds() <= attribute_stale_after_seconds
            },
            key=str,
        )
        # Bound each attribute statement rather than repeating an oversized
        # per-collection lateral join until its 5-second SQL deadline expires.
        # Deduplicate across batches by immutable fact ID, as the original
        # DISTINCT did for the single statement. Both knowledge cutoffs stay intact.
        point_attributes: dict[UUID, GiftAttribute] = {}
        for offset in range(0, len(points), 128):
            chunk = points[offset : offset + 128]
            # Three array parameters also avoid the PostgreSQL parameter ceiling for
            # large but permitted historical windows.
            windows = (
                func.unnest(
                    sql_cast([p[0] for p in chunk], ARRAY(Uuid)),
                    sql_cast([p[1] for p in chunk], ARRAY(String)),
                    sql_cast([p[2] for p in chunk], ARRAY(DateTime(timezone=True))),
                )
                .table_valued("gift_id", "source", "observed_at")
                .render_derived(name="quote_windows")
            )
            # An indexed per-window lookup avoids materializing the quadratic
            # quote-by-history join before ranking. Late ingestion remains bounded
            # by the request cutoff, preserving the original two-clock semantics.
            # One backward index seek per supported kind, rather than DISTINCT ON
            # reading every historical repetition of all three attributes.
            attribute_lookup = union_all(
                *(
                    select(GiftAttribute)
                    .where(
                        GiftAttribute.gift_id == windows.c.gift_id,
                        GiftAttribute.source == windows.c.source,
                        GiftAttribute.kind == kind,
                        GiftAttribute.observed_at <= windows.c.observed_at,
                        GiftAttribute.ingested_at <= at,
                    )
                    .order_by(
                        GiftAttribute.observed_at.desc(),
                    )
                    .limit(1)
                    .correlate(windows)
                    for kind in ("model", "backdrop", "symbol")
                )
            ).lateral()
            attribute_projection = aliased(GiftAttribute, attribute_lookup)
            # The indexed seek already visits the attribute heap. Return its bounded
            # row directly instead of performing thousands of UUID index probes again.
            attribute_statement = (
                select(attribute_projection)
                .select_from(windows.join(attribute_lookup, true()))
                .distinct()
            )
            for attribute in (await session.scalars(attribute_statement.limit(max_rows + 1))).all():
                point_attributes[attribute.id] = attribute
            if len(point_attributes) > max_rows:
                raise AnalyticsCapacityError("analytics_capacity_exceeded")
        preloaded_attributes = list(point_attributes.values())
    elif compact_attributes and rows:
        attribute_statement = _historical_attributes(gift_ids, at, max_rows)
    attribute_read = attribute_statement.limit(max_rows + 1)
    if not (compact_attributes and rows):
        attribute_read = attribute_read.order_by(GiftAttribute.observed_at, GiftAttribute.id)
    attributes = (
        preloaded_attributes
        if preloaded_attributes is not None
        else (
            (
                await session.scalars(
                    attribute_read,
                )
            ).all()
            if gift_ids
            else []
        )
    )
    # Ordering a bounded primary-key set by the global observation index can
    # make PostgreSQL scan millions of unrelated history rows. Sort the small
    # materialized result instead; history/window selection is unchanged.
    attributes = sorted(attributes, key=lambda a: (a.observed_at, a.id))
    # Scan baselines are per source/currency; NONE is the explicit empty-scan marker.
    scan_rank = (
        select(
            CollectionSnapshot.id,
            func.row_number()
            .over(
                partition_by=(CollectionSnapshot.source, CollectionSnapshot.currency),
                order_by=(
                    CollectionSnapshot.observed_at.desc(),
                    CollectionSnapshot.ingested_at.desc(),
                ),
            )
            .label("rn"),
        )
        .where(
            CollectionSnapshot.collection_id == collection_id,
            CollectionSnapshot.currency.in_((currency, "NONE")),
            CollectionSnapshot.observed_at <= start,
            CollectionSnapshot.ingested_at <= start,
        )
        .subquery()
    )
    scans = (
        await session.scalars(
            select(CollectionSnapshot)
            .where(
                CollectionSnapshot.collection_id == collection_id,
                CollectionSnapshot.currency.in_((currency, "NONE")),
                CollectionSnapshot.observed_at <= at,
                CollectionSnapshot.ingested_at <= at,
                or_(
                    CollectionSnapshot.observed_at > start,
                    CollectionSnapshot.ingested_at > start,
                    CollectionSnapshot.id.in_(select(scan_rank.c.id).where(scan_rank.c.rn == 1)),
                ),
            )
            .order_by(CollectionSnapshot.observed_at, CollectionSnapshot.id)
            .limit(max_rows + 1),
        )
    ).all()
    if len(attributes) > max_rows or len(scans) > max_rows:
        raise AnalyticsCapacityError("analytics_capacity_exceeded")
    return Dataset(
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
            for a in attributes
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
    )


async def persist_simulation(
    session: AsyncSession,
    result: BacktestResult,
    recorded_at: datetime | None = None,
    max_bytes: int = 2_000_000,
) -> StoredResult:
    """Append a completed simulation atomically, idempotently. Never touches source history."""
    recorded_at = recorded_at or utcnow()
    if recorded_at.tzinfo is None or recorded_at < result.end:
        raise ValueError("simulation_recording_must_follow_end")
    run_id = UUID(result.id)
    await session.execute(text("SELECT pg_advisory_xact_lock(719304301)"))
    existing = await session.get(SimulationArtifact, run_id)
    if existing:
        stored = BacktestResult.model_validate(existing.payload)
        if stored != result:
            raise ValueError("simulation_identity_conflict")
        return StoredResult(recorded_at=existing.created_at, result=stored)
    payload = result.model_dump(mode="json")
    if len(result.model_dump_json().encode("utf-8")) > max_bytes:
        raise AnalyticsCapacityError("simulation_artifact_capacity_exceeded")
    session.add(
        StrategyRun(
            id=run_id,
            as_of=result.end,
            created_at=recorded_at,
            version=result.version,
            parameters=result.strategy.model_dump(mode="json"),
        )
    )
    await session.flush()

    def row_id(kind: str, public_id: str) -> UUID:
        return uuid5(run_id, f"{kind}:{public_id}")

    session.add_all(
        [
            Signal(
                id=row_id("signal", s.id),
                strategy_run_id=run_id,
                listing_id=UUID(s.listing_id),
                observed_at=s.timestamp,
                ingested_at=recorded_at,
                decomposition=s.model_dump(mode="json"),
            )
            for s in result.signals
            if s.listing_id is not None
        ]
    )
    session.add_all(
        [
            PaperOrder(
                id=row_id("order", o.id),
                strategy_run_id=run_id,
                listing_id=UUID(o.listing_id),
                observed_at=o.created_at,
                ingested_at=recorded_at,
                state=o.state,
                assumptions=o.model_dump(mode="json"),
            )
            for o in result.orders
        ]
    )
    await session.flush()
    session.add_all(
        [
            PaperPosition(
                id=row_id("position", p.id),
                order_id=row_id("order", p.order_id),
                gift_id=UUID(p.gift_id),
                opened_at=p.opened_at,
                state=p.state,
            )
            for p in result.positions
        ]
    )
    await session.flush()
    session.add_all(
        [
            PaperTrade(
                id=row_id("trade", t.id),
                position_id=row_id("position", t.position_id),
                currency=t.currency,
                price=t.price,
                fees=t.hypothetical_fees,
                observed_at=t.timestamp,
                ingested_at=recorded_at,
                execution_evidence=t.model_dump(mode="json"),
            )
            for t in result.trades
        ]
    )
    session.add(
        SimulationArtifact(
            run_id=run_id,
            collection_id=result.collection_id,
            currency=result.currency,
            start=result.start,
            end=result.end,
            created_at=recorded_at,
            payload=payload,
        )
    )
    await session.flush()
    return StoredResult(recorded_at=recorded_at, result=result)


async def simulation_results(
    session: AsyncSession,
    at: datetime,
    run_id: UUID | None = None,
    collection_id: str | None = None,
    max_runs: int = 50,
) -> list[StoredResult]:
    statement = select(SimulationArtifact).where(
        SimulationArtifact.created_at <= at, SimulationArtifact.end <= at
    )
    if run_id is not None:
        statement = statement.where(SimulationArtifact.run_id == run_id)
    if collection_id is not None:
        statement = statement.where(SimulationArtifact.collection_id == collection_id)
    rows = list(
        (
            await session.scalars(
                statement.order_by(
                    SimulationArtifact.created_at.desc(), SimulationArtifact.run_id
                ).limit(max_runs + 1)
            )
        ).all()
    )
    if len(rows) > max_runs:
        raise AnalyticsCapacityError("simulation_read_capacity_exceeded_use_run_filter")
    return [
        StoredResult(recorded_at=row.created_at, result=BacktestResult.model_validate(row.payload))
        for row in rows
    ]


async def persist_research(
    session: AsyncSession,
    result: ResearchResult,
    recorded_at: datetime | None = None,
    max_bytes: int = 4_000_000,
):
    recorded_at = recorded_at or utcnow()
    if recorded_at.tzinfo is None or recorded_at < result.end:
        raise ValueError("research_recording_must_follow_end")
    if len(result.model_dump_json().encode()) > max_bytes:
        raise AnalyticsCapacityError("research_artifact_capacity_exceeded")
    await session.execute(text("SELECT pg_advisory_xact_lock(719304501)"))
    key = UUID(result.id)
    existing = await session.get(ResearchArtifact, key)
    if existing:
        if ResearchResult.model_validate(existing.payload) != result:
            raise ValueError("research_identity_conflict")
        return existing.created_at
    session.add(
        ResearchArtifact(
            id=key,
            collection_id=result.collection_id,
            currency=result.currency,
            start=result.start,
            split=result.split,
            end=result.end,
            created_at=recorded_at,
            payload=result.model_dump(mode="json"),
        )
    )
    await session.flush()
    return recorded_at


async def research_reports(
    session: AsyncSession,
    at: datetime,
    report_id: UUID | None = None,
    collection_id: str | None = None,
    limit: int = 10,
):
    statement = select(ResearchArtifact).where(
        ResearchArtifact.created_at <= at, ResearchArtifact.end <= at
    )
    if report_id:
        statement = statement.where(ResearchArtifact.id == report_id)
    if collection_id:
        statement = statement.where(ResearchArtifact.collection_id == collection_id)
    rows = (
        await session.scalars(
            statement.order_by(ResearchArtifact.created_at.desc(), ResearchArtifact.id).limit(limit)
        )
    ).all()
    return [
        {"recorded_at": row.created_at, "result": ResearchResult.model_validate(row.payload)}
        for row in rows
    ]


async def collector_status(session: AsyncSession, settings, at: datetime):
    result = {}
    for source in ("telegram", "portals", "tonnel", "getgems"):
        if settings.getgems_liquidity_enabled and source != "getgems":
            result[source] = {
                "worker_state": "paused",
                "worker_alive": False,
                "paused": True,
                "data_stale": None,
                "reason": "getgems_only_product",
                "history_preserved": True,
                "market_write_enabled": False,
            }
            continue
        state = await session.get(CollectorState, source)
        run = await session.scalar(
            select(CollectorRun)
            .where(CollectorRun.source == source, CollectorRun.started_at <= at)
            .order_by(CollectorRun.started_at.desc())
            .limit(1)
        )
        clocks = []
        for clock in (ListingSnapshot.ingested_at, ListingSnapshot.observed_at):
            clocks.append(
                await session.scalar(
                    select(clock)
                    .join(Listing, Listing.id == ListingSnapshot.listing_id)
                    .where(
                        Listing.source == source,
                        ListingSnapshot.observed_at <= at,
                        ListingSnapshot.ingested_at <= at,
                    )
                    .order_by(clock.desc())
                    .limit(1)
                )
            )
        source_data, source_observation = clocks
        # Heartbeat is a current projection, never a reconstructed historical liveness claim.
        age = (
            (at - state.heartbeat_at).total_seconds()
            if state and state.heartbeat_at <= at
            else None
        )
        result[source] = {
            "worker_state": state.state if state and age is not None else "unknown",
            "heartbeat_age_seconds": age,
            "worker_alive": age is not None
            and age <= max(60, 3 * settings.collector_heartbeat_seconds)
            and state is not None
            and state.state != "stopped",
            "heartbeat_basis": "current_projection_not_historical_liveness",
            "interval_seconds": state.interval_seconds
            if state
            else settings.collect_interval_seconds,
            "last_run_status": run.status
            if run and (run.ended_at is None or run.ended_at <= at)
            else "running_or_unknown_at_cutoff",
            "last_run_started_at": run.started_at if run else None,
            "last_run_ended_at": run.ended_at
            if run and run.ended_at and run.ended_at <= at
            else None,
            "error_code": run.error_code if run and run.ended_at and run.ended_at <= at else None,
            "worker_error_code": state.error_code if state and age is not None else None,
            "cooldown_until": await source_cooldown_until(session, source, at),
            "last_data_ingested_at": source_data,
            "last_data_observed_at": source_observation,
            "data_age_seconds": (at - source_observation).total_seconds()
            if source_observation
            else None,
            "data_stale": source_observation is None
            or (at - source_observation).total_seconds() > settings.analytics_stale_seconds,
            "market_write_enabled": False,
        }
    return result


async def discovery_status(session: AsyncSession, settings, at: datetime):
    event = await session.scalar(
        select(SystemEvent)
        .where(
            SystemEvent.source == "discovery",
            SystemEvent.kind.in_(("scope_discovery_completed", "scope_discovery_failed")),
            SystemEvent.observed_at <= at,
            SystemEvent.ingested_at <= at,
        )
        .order_by(SystemEvent.observed_at.desc())
        .limit(1)
    )
    return {
        "enabled": settings.discovery_enabled,
        "last_status": event.kind if event else "unknown",
        "last_observed_at": event.observed_at if event else None,
        "next_due_at": event.observed_at + timedelta(seconds=settings.discovery_interval_seconds)
        if event
        else None,
        "code": event.details.get("code") if event else None,
        "evidence": event.details.get("evidence") if event else None,
        "new_scope_count": event.details.get("new_scope_count") if event else None,
        "catalogue_count": event.details.get("catalogue_count") if event else None,
        "marketplace_write_enabled": False,
    }


async def dataset_growth(
    session: AsyncSession,
    at: datetime,
    start: datetime,
    collection_id: str | None = None,
):
    eligible = [ListingSnapshot.observed_at <= at, ListingSnapshot.ingested_at <= at]
    if collection_id:
        eligible.append(Listing.collection_id == collection_id)
    listing_counts = (
        select(
            ListingSnapshot.listing_id,
            ListingSnapshot.currency,
            func.count().label("snapshots"),
            func.min(ListingSnapshot.ingested_at).label("first_ingested_at"),
            func.max(ListingSnapshot.ingested_at).label("last_ingested_at"),
        )
        .where(*eligible)
        .group_by(ListingSnapshot.listing_id, ListingSnapshot.currency)
    )
    if collection_id:
        listing_counts = listing_counts.join(Listing, Listing.id == ListingSnapshot.listing_id)
    per_listing = listing_counts.subquery()
    statement = (
        select(
            Listing.source,
            per_listing.c.currency,
            sql_cast(func.sum(per_listing.c.snapshots), BigInteger),
            func.count(),
            func.min(per_listing.c.first_ingested_at),
            func.max(per_listing.c.last_ingested_at),
        )
        .join(Listing, Listing.id == per_listing.c.listing_id)
        .group_by(Listing.source, per_listing.c.currency)
    )
    sources = [
        {
            "source": row[0],
            "currency": row[1],
            "snapshots": row[2],
            "unique_listings": row[3],
            "first_ingested_at": row[4],
            "last_ingested_at": row[5],
        }
        for row in (await session.execute(statement)).all()
    ]
    bucket = func.date_trunc("hour", ListingSnapshot.ingested_at)
    rows = (
        await session.execute(
            select(bucket, Listing.source, func.count())
            .join(Listing, Listing.id == ListingSnapshot.listing_id)
            .where(*eligible, ListingSnapshot.ingested_at >= start)
            .group_by(bucket, Listing.source)
            .order_by(bucket, Listing.source)
        )
    ).all()
    alias_query = select(CollectionAlias).where(CollectionAlias.created_at <= at)
    if collection_id:
        alias_query = alias_query.where(CollectionAlias.collection_id == collection_id)
    aliases = (await session.scalars(alias_query)).all()
    return {
        "as_of": at,
        "start": start,
        "sources": sources,
        "total_snapshots": sum(x["snapshots"] for x in sources),
        "hourly_growth": [{"hour": r[0], "source": r[1], "new_observations": r[2]} for r in rows],
        "verified_market_scopes": [
            {
                "source": a.source,
                "collection_id": a.collection_id,
                "source_collection_id": a.source_collection_id,
                "evidence": a.mapping_evidence,
                "verified_at": a.created_at,
            }
            for a in aliases
        ],
        "counts_are_observations_not_sales": True,
    }


async def persist_learning(
    session: AsyncSession,
    kind: str,
    payload: dict,
    recorded_at: datetime | None = None,
) -> datetime:
    """Append derived artifacts only. Idempotent retries cannot alter recorded evidence."""
    from app.learning.models import Evaluation, Forecast, ModelReport

    recorded_at = recorded_at or utcnow()
    from app.domain import Canonical

    types: dict[str, type[Canonical]] = {
        "model": ModelReport,
        "forecast": Forecast,
        "evaluation": Evaluation,
    }
    if kind in types:
        payload = types[kind].model_validate(payload).model_dump(mode="json")
    elif kind != "worker":
        raise ValueError("invalid_learning_artifact_kind")
    at = datetime.fromisoformat(payload["as_of"].replace("Z", "+00:00"))
    if recorded_at.tzinfo is None or at.tzinfo is None or recorded_at < at:
        raise ValueError("learning_recording_must_follow_asof")
    if kind == "evaluation":
        target = datetime.fromisoformat(payload["target_at"].replace("Z", "+00:00"))
        if at < target:
            raise ValueError("evaluation_before_forecast_target")
    if len(__import__("json").dumps(payload).encode()) > 12_000_000:
        raise AnalyticsCapacityError("learning_artifact_capacity_exceeded")
    key = UUID(payload["id"])
    # Serialize writes to this derived table only, never acquire collector ingestion locks.
    await session.execute(text("SELECT pg_advisory_xact_lock(719306011)"))
    previous = await session.get(LearningArtifact, key)
    if previous:
        if previous.kind != kind or previous.payload != payload:
            raise ValueError("learning_artifact_identity_conflict")
        return previous.recorded_at
    session.add(
        LearningArtifact(
            id=key,
            kind=kind,
            collection_id=payload.get("collection_id"),
            currency=payload.get("currency"),
            horizon_seconds=payload.get("horizon_seconds"),
            as_of=at,
            target_at=(
                datetime.fromisoformat(payload["target_at"].replace("Z", "+00:00"))
                if payload.get("target_at")
                else None
            ),
            recorded_at=recorded_at,
            parent_id=UUID(payload["forecast_id"]) if kind == "evaluation" else None,
            payload=payload,
        )
    )
    await session.flush()
    return recorded_at


async def learning_artifacts(
    session: AsyncSession,
    kind: str,
    at: datetime,
    collection_id: str | None = None,
    currency: str | None = None,
    horizon: int | None = None,
    limit: int = 100,
    artifact_id: UUID | None = None,
    worker_state: str | None = None,
    metadata_only: bool = False,
) -> list[dict]:
    statement = select(LearningArtifact).where(
        LearningArtifact.kind == kind,
        LearningArtifact.as_of <= at,
        LearningArtifact.recorded_at <= at,
    )
    if collection_id:
        statement = statement.where(LearningArtifact.collection_id == collection_id)
    if currency:
        statement = statement.where(LearningArtifact.currency == currency)
    if horizon:
        statement = statement.where(LearningArtifact.horizon_seconds == horizon)
    if artifact_id:
        statement = statement.where(LearningArtifact.id == artifact_id)
    if worker_state is not None:
        statement = statement.where(
            LearningArtifact.kind == "worker",
            LearningArtifact.payload["state"].as_string() == worker_state,
        )
    if metadata_only:
        from sqlalchemy.dialects.postgresql import JSONB

        statement = statement.with_only_columns(
            LearningArtifact.recorded_at,
            sql_cast(LearningArtifact.payload, JSONB).op("-")("model_json").label("payload"),
        )
        items = (
            await session.execute(
                statement.order_by(LearningArtifact.recorded_at.desc(), LearningArtifact.id).limit(
                    limit
                )
            )
        ).all()
        return [{"recorded_at": r.recorded_at, "result": r.payload} for r in items]
    rows = (
        await session.scalars(
            statement.order_by(LearningArtifact.recorded_at.desc(), LearningArtifact.id).limit(
                limit
            )
        )
    ).all()
    return [{"recorded_at": r.recorded_at, "result": r.payload} for r in rows]


async def pending_learning_forecasts(session: AsyncSession, at: datetime, limit: int = 200):
    from sqlalchemy.orm import aliased

    evaluation = aliased(LearningArtifact)
    # A nested-loop anti-join with LIMIT assumes early pending rows. After long
    # accumulation it instead probes every already-evaluated forecast in the
    # oldest prefix. Hash the narrow parent IDs once; exclude NULL explicitly
    # so NOT IN retains the original NOT EXISTS semantics.
    await session.execute(text("SET LOCAL work_mem = '64MB'"))
    evaluated_ids = select(evaluation.parent_id).where(
        evaluation.kind == "evaluation", evaluation.parent_id.is_not(None)
    )
    statement = (
        select(LearningArtifact.id)
        .where(
            LearningArtifact.kind == "forecast",
            LearningArtifact.target_at <= at,
            LearningArtifact.recorded_at <= at,
            LearningArtifact.id.not_in(evaluated_ids),
        )
        .order_by(LearningArtifact.target_at, LearningArtifact.id)
        .limit(limit)
    )
    # Finish the narrow anti-join and LIMIT before fetching forecast JSON.
    pending = statement.cte("pending_learning_ids").prefix_with("MATERIALIZED")
    payloads = (
        select(LearningArtifact.payload)
        .join(pending, pending.c.id == LearningArtifact.id)
        .order_by(LearningArtifact.target_at, LearningArtifact.id)
    )
    return list((await session.scalars(payloads)).all())


async def recorded_learning_examples(
    session: AsyncSession,
    collection_id: str,
    currency: str,
    horizon: int,
    at: datetime,
    start: datetime,
    max_rows: int,
    version: str | None = None,
    feature_count: int | None = None,
):
    """Training uses frozen live forecasts + subsequently recorded outcomes, not today's history."""
    from collections import Counter

    from sqlalchemy.orm import aliased

    from app.learning.models import Evaluation, Example, Forecast

    parent = aliased(LearningArtifact)
    statement = (
        select(parent.payload, LearningArtifact.payload, LearningArtifact.recorded_at)
        .join(
            parent,
            LearningArtifact.parent_id == parent.id,
        )
        .where(
            LearningArtifact.kind == "evaluation",
            parent.kind == "forecast",
            parent.collection_id == collection_id,
            parent.currency == currency,
            parent.horizon_seconds == horizon,
            parent.as_of >= start,
            parent.as_of <= at,
            parent.recorded_at <= at,
            LearningArtifact.recorded_at <= at,
            LearningArtifact.as_of <= at,
            LearningArtifact.payload["status"].as_string() == "available",
        )
        .order_by(parent.as_of, parent.id)
        .limit(max_rows + 1)
    )
    if version is not None:
        statement = statement.where(parent.payload["version"].as_string() == version)
    if feature_count is not None:
        statement = statement.where(
            func.json_array_length(parent.payload["frame"]["features"]) == feature_count
        )
    rows = (await session.execute(statement)).all()
    if len(rows) > max_rows:
        raise AnalyticsCapacityError("learning_recorded_example_capacity_exceeded")
    counts = Counter(forecast["as_of"] for forecast, _, _ in rows)
    result = []
    for raw, outcome, recorded in rows:
        value, evaluation = Forecast.model_validate(raw), Evaluation.model_validate(outcome)
        if evaluation.label is None:
            continue
        result.append(
            Example(
                frame=value.frame,
                target_at=value.target_at,
                label_available_at=recorded,
                label=evaluation.label,
                label_snapshot_ids=evaluation.label_snapshot_ids,
                label_run_ids=evaluation.label_run_ids,
                weight=max(0.001, float(value.frame.confidence)) / counts[raw["as_of"]],
                origin="recorded_forecast",
            )
        )
    return tuple(result)


async def learning_feedback_metrics(session: AsyncSession, at: datetime) -> list[dict]:
    """Macro-average matured errors per UTC hour; keep currencies/scopes/models separate."""
    from sqlalchemy import case

    outcome = LearningArtifact.payload
    available = outcome["status"].as_string() == "available"
    bucket = func.date_trunc("hour", LearningArtifact.target_at)
    dimensions = (
        LearningArtifact.collection_id,
        LearningArtifact.currency,
        LearningArtifact.horizon_seconds,
        outcome["model_id"].as_string().label("model_id"),
    )
    hourly = (
        select(
            *dimensions,
            bucket.label("bucket"),
            func.count().label("total"),
            func.sum(case((available, 1), else_=0)).label("available"),
            func.avg(case((available, outcome["absolute_log_error"].as_float()))).label("error"),
            func.avg(case((available, outcome["baseline_absolute_log_error"].as_float()))).label(
                "baseline_error"
            ),
            func.avg(case((available, outcome["pinball_loss"].as_float()))).label("pinball"),
            func.avg(
                case((available, case((outcome["interval_hit"].as_boolean(), 1.0), else_=0.0)))
            ).label("hit_ratio"),
        )
        .where(
            LearningArtifact.kind == "evaluation",
            LearningArtifact.as_of <= at,
            LearningArtifact.recorded_at <= at,
            LearningArtifact.target_at <= at,
        )
        .group_by(*dimensions, bucket)
        .subquery()
    )
    grouped = (
        hourly.c.collection_id,
        hourly.c.currency,
        hourly.c.horizon_seconds,
        hourly.c.model_id,
    )
    statement = (
        select(
            *grouped,
            func.sum(hourly.c.available).label("available_forecasts"),
            func.sum(hourly.c.total - hourly.c.available).label("unavailable_forecasts"),
            func.sum(case((hourly.c.available > 0, 1), else_=0)).label("time_buckets_with_labels"),
            func.avg(hourly.c.error).label("mae_log_macro"),
            func.avg(hourly.c.baseline_error).label("baseline_mae_log_macro"),
            func.avg(hourly.c.pinball).label("pinball_macro"),
            func.avg(hourly.c.hit_ratio).label("empirical_interval_hit_ratio_macro"),
        )
        .group_by(*grouped)
        .order_by(*grouped)
        .limit(1001)
    )
    rows = (await session.execute(statement)).mappings().all()
    if len(rows) > 1000:
        raise AnalyticsCapacityError("learning_metrics_capacity_exceeded")
    return [dict(row) for row in rows]
