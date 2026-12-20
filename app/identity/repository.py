"""Bounded reconciliation from persisted evidence. GET readers never write."""

import asyncio
import re
from datetime import datetime
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import String, Uuid, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain import utcnow
from app.identity.engine import (
    CONFLICT,
    PROBABLE,
    UNRESOLVED,
    VERSION,
    Ask,
    attribute_conflicts,
    classify,
)
from app.identity.models import IdentityEvidence
from app.models import (
    CollectionAlias,
    Gift,
    GiftAlias,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    SystemEvent,
)

LIMIT = 20000
LOCK = 719304291
SLUG = re.compile(r"https://t\.me/nft/([A-Za-z][A-Za-z0-9]*-[1-9][0-9]*)$")


def public_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme != "https" or url.query or url.fragment or url.username or url.password:
        return None
    if url.hostname == "t.me" and SLUG.fullmatch(value):
        return value
    if url.hostname == "fragment.com" and re.fullmatch(
        r"/gift/[a-z][a-z0-9]*-[1-9][0-9]*", url.path
    ):
        return value
    return None


class IdentityCapacityError(RuntimeError):
    pass


async def status_totals(
    session: AsyncSession, at: datetime, *, use_projection: bool = True
) -> dict:
    """Aggregate latest decisions in SQL; market size must not cap a status read."""
    rank = (
        select(
            IdentityEvidence.source,
            IdentityEvidence.source_gift_id,
            IdentityEvidence.status,
            IdentityEvidence.canonical_gift_id,
        )
        .where(IdentityEvidence.observed_at <= at, IdentityEvidence.ingested_at <= at)
        .distinct(
            IdentityEvidence.source,
            IdentityEvidence.source_gift_id,
            IdentityEvidence.source_listing_id,
            IdentityEvidence.currency,
        )
        .order_by(
            IdentityEvidence.source,
            IdentityEvidence.source_gift_id,
            IdentityEvidence.source_listing_id,
            IdentityEvidence.currency,
            IdentityEvidence.observed_at.desc(),
            IdentityEvidence.ingested_at.desc(),
            IdentityEvidence.id.desc(),
        )
    )
    if use_projection:
        # Heads are maintained atomically by the evidence INSERT trigger. When a
        # head is later than either knowledge clock, seek its historical predecessor.
        # No mutable canonical flag or future decision can enter an as-of result.
        latest = (
            text("""
          SELECT source,source_gift_id,status,canonical_gift_id FROM identity_heads
          WHERE observed_at<=:at AND ingested_at<=:at
          UNION ALL
          SELECT old.source,old.source_gift_id,old.status,old.canonical_gift_id
          FROM identity_heads h CROSS JOIN LATERAL (
            SELECT e.source,e.source_gift_id,e.status,e.canonical_gift_id
            FROM identity_evidence e
            WHERE e.source=h.source AND e.source_gift_id=h.source_gift_id
              AND e.source_listing_id IS NOT DISTINCT FROM h.source_listing_id
              AND e.currency IS NOT DISTINCT FROM h.currency
              AND e.observed_at<=:at AND e.ingested_at<=:at
            ORDER BY e.observed_at DESC,e.ingested_at DESC,e.id DESC LIMIT 1
          ) old WHERE h.observed_at>:at OR h.ingested_at>:at
        """)
            .bindparams(at=at)
            .columns(source=String, source_gift_id=String, status=String, canonical_gift_id=Uuid)
            .cte("identity_latest_status")
        )
    else:
        latest = rank.cte("identity_latest_status")
    subjects = (
        select(latest.c.source, latest.c.source_gift_id, latest.c.status).distinct().subquery()
    )
    count_rows = (
        select(subjects.c.status, func.count().label("n")).group_by(subjects.c.status).subquery()
    )
    multi = (
        select(latest.c.canonical_gift_id)
        .where(latest.c.status == "CANONICAL_CONFIRMED", latest.c.canonical_gift_id.is_not(None))
        .group_by(latest.c.canonical_gift_id)
        .having(func.count(func.distinct(latest.c.source)) >= 2)
        .subquery()
    )
    cross = select(func.count()).select_from(multi).scalar_subquery()
    fragment_rows = (
        select(latest.c.status, func.count().label("n"))
        .where(latest.c.source == "fragment")
        .group_by(latest.c.status)
    ).subquery()
    counts = select(func.json_object_agg(count_rows.c.status, count_rows.c.n)).scalar_subquery()
    fragment = select(
        func.json_object_agg(fragment_rows.c.status, fragment_rows.c.n)
    ).scalar_subquery()
    totals = await session.scalar(
        select(
            func.json_build_object(
                "counts",
                counts,
                "confirmed_cross_source_gifts",
                cross,
                "fragment",
                fragment,
            )
        )
    )
    if not isinstance(totals, dict):
        raise IdentityCapacityError("identity_status_unavailable")
    return {
        "counts": totals["counts"] or {},
        "confirmed_cross_source_gifts": totals["confirmed_cross_source_gifts"],
        "fragment": totals["fragment"] or {},
    }


async def latest_snapshots(
    session: AsyncSession,
    at: datetime,
    gift_id: UUID | None = None,
    collection_id: str | None = None,
    multi_source_only: bool = False,
    fresh_since: datetime | None = None,
):
    ranked = select(
        ListingSnapshot.id,
        func.row_number()
        .over(
            partition_by=(ListingSnapshot.listing_id, ListingSnapshot.currency),
            order_by=(
                ListingSnapshot.observed_at.desc(),
                ListingSnapshot.ingested_at.desc(),
                ListingSnapshot.id.desc(),
            ),
        )
        .label("rn"),
    ).where(ListingSnapshot.observed_at <= at, ListingSnapshot.ingested_at <= at)
    if fresh_since is not None:
        ranked = ranked.where(ListingSnapshot.observed_at >= fresh_since)
    if gift_id or collection_id or multi_source_only:
        ranked = ranked.join(Listing)
    if gift_id:
        ranked = ranked.where(Listing.gift_id == gift_id)
    if collection_id:
        ranked = ranked.where(Listing.collection_id == collection_id)
    if multi_source_only:
        candidates = (
            select(Listing.gift_id)
            .join(ListingSnapshot)
            .where(ListingSnapshot.observed_at <= at, ListingSnapshot.ingested_at <= at)
            .group_by(Listing.gift_id, ListingSnapshot.currency)
            .having(func.count(func.distinct(Listing.source)) >= 2)
        )
        if fresh_since is not None:
            # This reader is selecting simultaneous fresh pairs. A historical
            # second source cannot qualify a gift that has only one fresh side.
            candidates = candidates.where(ListingSnapshot.observed_at >= fresh_since)
        ranked = ranked.where(Listing.gift_id.in_(candidates))
    rank = ranked.subquery()
    rows = (
        await session.execute(
            select(ListingSnapshot, Listing, Gift)
            .join(rank, rank.c.id == ListingSnapshot.id)
            .join(Listing, Listing.id == ListingSnapshot.listing_id)
            .join(Gift, Gift.id == Listing.gift_id)
            .where(rank.c.rn == 1)
            .order_by(Listing.id)
            .limit(LIMIT + 1)
        )
    ).all()
    if len(rows) > LIMIT:
        raise IdentityCapacityError("identity_listing_capacity_exceeded")
    return rows


async def attributes(
    session: AsyncSession, at: datetime, gifts: list[UUID]
) -> dict[UUID, dict[str, dict[str, str]]]:
    if not gifts:
        return {}
    rank = (
        select(
            GiftAttribute.id,
            func.row_number()
            .over(
                partition_by=(GiftAttribute.gift_id, GiftAttribute.source, GiftAttribute.kind),
                order_by=(
                    GiftAttribute.observed_at.desc(),
                    GiftAttribute.ingested_at.desc(),
                    GiftAttribute.id.desc(),
                ),
            )
            .label("rn"),
        )
        .where(
            GiftAttribute.gift_id.in_(gifts),
            GiftAttribute.observed_at <= at,
            GiftAttribute.ingested_at <= at,
        )
        .subquery()
    )
    rows = (
        await session.scalars(
            select(GiftAttribute)
            .join(rank, rank.c.id == GiftAttribute.id)
            .where(rank.c.rn == 1)
            .limit(LIMIT * 9 + 1)
        )
    ).all()
    if len(rows) > LIMIT * 9:
        raise IdentityCapacityError("identity_attribute_capacity_exceeded")
    output: dict[UUID, dict[str, dict[str, str]]] = {}
    for row in rows:
        output.setdefault(row.gift_id, {}).setdefault(row.source, {})[row.kind] = row.name
    return output


async def latest_evidence(
    session: AsyncSession,
    at: datetime,
    gift_id: UUID | None = None,
    collection_id: str | None = None,
    gift_ids=None,
):
    query = select(
        IdentityEvidence.id,
        func.row_number()
        .over(
            partition_by=(
                IdentityEvidence.source,
                IdentityEvidence.source_gift_id,
                IdentityEvidence.source_listing_id,
                IdentityEvidence.currency,
            ),
            order_by=(
                IdentityEvidence.observed_at.desc(),
                IdentityEvidence.ingested_at.desc(),
                IdentityEvidence.id.desc(),
            ),
        )
        .label("rn"),
    ).where(IdentityEvidence.observed_at <= at, IdentityEvidence.ingested_at <= at)
    if gift_id:
        query = query.where(IdentityEvidence.canonical_gift_id == gift_id)
    if collection_id:
        query = query.where(
            IdentityEvidence.canonical_gift_id.in_(
                select(Gift.id).where(Gift.collection_id == collection_id)
            )
        )
    if gift_ids is not None:
        query = query.where(IdentityEvidence.canonical_gift_id.in_(gift_ids))
    rank = query.subquery()
    rows = (
        await session.scalars(
            select(IdentityEvidence)
            .join(rank, rank.c.id == IdentityEvidence.id)
            .where(rank.c.rn == 1)
            .order_by(IdentityEvidence.source, IdentityEvidence.source_gift_id)
            .limit(LIMIT + 1)
        )
    ).all()
    if len(rows) > LIMIT:
        raise IdentityCapacityError("identity_evidence_capacity_exceeded")
    return rows


async def reconcile(
    session: AsyncSession,
    at: datetime,
    recorded_at: datetime | None = None,
    collection_id: str | None = None,
) -> dict:
    """Reserve the runtime lock and append decisions without mutating source history."""
    if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:lock)"), {"lock": LOCK}):
        return {"status": "ALREADY_RUNNING", "created": 0}
    recorded = max(at, recorded_at or utcnow())
    rows = await latest_snapshots(session, at, collection_id=collection_id)
    attrs = await attributes(session, at, list({g.id for _, _, g in rows}))
    mappings = (
        await session.scalars(select(CollectionAlias).where(CollectionAlias.created_at <= at))
    ).all()
    map_index = {(m.source, m.source_collection_id): m for m in mappings}
    aliases = (
        await session.scalars(
            select(GiftAlias).where(GiftAlias.gift_id.in_(list({g.id for _, _, g in rows})))
        )
    ).all()
    native: dict[tuple[str, UUID], list[str]] = {}
    for alias in aliases:
        native.setdefault((alias.source, alias.gift_id), []).append(alias.source_gift_id)
    previous = await latest_evidence(session, at, collection_id=collection_id)
    conflict_keys = {(e.source, e.source_gift_id) for e in previous if e.status == CONFLICT}
    created = 0
    pending: dict[UUID, dict] = {}
    for snapshot, listing, gift in rows:
        provenance = snapshot.provenance or {}
        mapping = map_index.get((listing.source, provenance.get("source_collection_id", "")))
        verified = bool(
            mapping
            and mapping.collection_id == gift.collection_id
            and mapping.mapping_evidence == provenance.get("mapping_evidence")
        )
        official = bool(
            listing.source == "telegram"
            and snapshot.listing_url
            and SLUG.fullmatch(snapshot.listing_url)
        )
        matching_native = [
            candidate
            for candidate in native.get((listing.source, gift.id), [])
            if listing.source_listing_id in (candidate, f"{candidate}:{snapshot.currency}")
        ]
        source_gift = matching_native[0] if matching_native else listing.source_listing_id
        conflicts = attribute_conflicts(attrs.get(gift.id, {}))
        if official and snapshot.listing_url:
            slug = snapshot.listing_url.rsplit("/", 1)[-1]
            if int(slug.rsplit("-", 1)[-1]) != gift.number or (
                gift.telegram_slug and slug.lower() != gift.telegram_slug.lower()
            ):
                conflicts.append("telegram_slug")
        status, reason = classify(
            verified_mapping=verified,
            official_slug=official,
            collection_verified=gift.collection_verified,
            conflicts=conflicts,
            prior_conflict=(listing.source, source_gift) in conflict_keys,
        )
        # Metadata corrections produce a new evidence event even for an unchanged ask snapshot.
        fingerprint = repr(
            (
                status,
                reason,
                sorted((s, sorted(a.items())) for s, a in attrs.get(gift.id, {}).items()),
            )
        )
        origin = str(snapshot.id) + ":" + str(uuid5(NAMESPACE_URL, fingerprint))
        event_id = uuid5(NAMESPACE_URL, f"{VERSION}:{listing.source}:{source_gift}:{origin}")
        evidence = {
            "source_snapshot_id": str(snapshot.id),
            "source_run_id": str(snapshot.run_id),
            "source_observed_at": snapshot.observed_at.isoformat(),
            "source_ingested_at": snapshot.ingested_at.isoformat(),
            "collection_id": gift.collection_id,
            "collectible_number": gift.number,
            "source_collection_id": provenance.get("source_collection_id"),
            "verified_mapping_evidence": mapping.mapping_evidence if verified and mapping else None,
            "authoritative_telegram_url": snapshot.listing_url if official else None,
            "attributes_by_source": attrs.get(gift.id, {}),
            "attribute_conflicts": conflicts,
            "native_id_is_telegram_unique_id": listing.source == "telegram"
            and bool(matching_native),
            "execution_confirmed": False,
        }
        pending[event_id] = dict(
            id=event_id,
            canonical_gift_id=gift.id,
            source=listing.source,
            currency=snapshot.currency,
            source_listing_id=listing.source_listing_id,
            source_gift_id=source_gift,
            source_url=public_url(snapshot.listing_url),
            origin_id=origin,
            identity_version=VERSION,
            status=status,
            conflict_reason=reason,
            identity_evidence=evidence,
            observed_at=at,
            ingested_at=recorded,
        )
    # A public source-native path alone cannot confirm a canonical mapping.
    events = (
        await session.scalars(
            select(SystemEvent)
            .where(
                SystemEvent.source == "fragment",
                SystemEvent.kind == "fragment_research_observation",
                SystemEvent.observed_at <= at,
                SystemEvent.ingested_at <= at,
            )
            .order_by(SystemEvent.observed_at.desc())
            .limit(24)
        )
    ).all()
    slug_index = {g.telegram_slug.lower(): g.id for _, _, g in rows if g.telegram_slug}
    for event in events:
        for fact in [
            *event.details.get("source_quote_proxies", []),
            *event.details.get("historical_claims", []),
        ]:
            path = fact.get("source_subject", "")
            if not isinstance(path, str) or not re.fullmatch(
                r"/gift/[a-z][a-z0-9]*-[1-9][0-9]*", path
            ):
                continue
            canonical = slug_index.get(path.removeprefix("/gift/"))
            if collection_id is not None and canonical is None:
                continue
            origin = f"{event.id}:{path}"
            event_id = uuid5(NAMESPACE_URL, f"{VERSION}:fragment:{origin}")
            pending[event_id] = dict(
                id=event_id,
                canonical_gift_id=canonical,
                source="fragment",
                currency="TON",
                source_listing_id=None,
                source_gift_id=path,
                source_url="https://fragment.com" + path,
                origin_id=origin,
                identity_version=VERSION,
                status=PROBABLE if canonical else UNRESOLVED,
                conflict_reason=None,
                observed_at=at,
                ingested_at=recorded,
                identity_evidence={
                    "source_event_id": str(event.id),
                    "source_subject": path,
                    "basis": (
                        "exact source-native slug candidate; "
                        "authoritative cross-source metadata not yet proven"
                    ),
                    "execution_confirmed": False,
                    "canonical_mapping_verified": False,
                },
            )
    values = list(pending.values())
    for offset in range(0, len(values), 500):
        result = await session.execute(
            insert(IdentityEvidence)
            .values(values[offset : offset + 500])
            .on_conflict_do_nothing()
            .returning(IdentityEvidence.id)
        )
        created += len(result.scalars().all())
    return {
        "status": "OK",
        "created": created,
        "listing_subjects_examined": len(rows),
        "fragment_observation_window": len(events),
        "marketplace_calls": 0,
    }


async def run_reconciler(
    sessions: async_sessionmaker[AsyncSession], interval_seconds: int = 300
) -> None:
    while True:
        try:
            async with sessions() as session:
                scopes = (await session.scalars(select(Listing.collection_id).distinct())).all()
            for scope in scopes:
                try:
                    async with sessions.begin() as session:
                        await session.execute(text("SET LOCAL statement_timeout = '30000ms'"))
                        await reconcile(session, utcnow(), collection_id=scope)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    async with sessions.begin() as session:
                        session.add(
                            SystemEvent(
                                kind="identity_reconciliation_error",
                                source="identity",
                                observed_at=utcnow(),
                                details={
                                    "error_code": "IDENTITY_RECONCILIATION_FAILED",
                                    "scope": scope,
                                },
                            )
                        )
        except asyncio.CancelledError:
            raise
        except Exception:
            # Safe aggregate event only; never export DB exception text or private payloads.
            try:
                async with sessions.begin() as session:
                    session.add(
                        SystemEvent(
                            kind="identity_reconciliation_error",
                            source="identity",
                            observed_at=utcnow(),
                            details={
                                "error_code": "IDENTITY_RECONCILIATION_FAILED",
                                "scope": "canonical_reconciliation",
                            },
                        )
                    )
            except Exception:
                pass  # Storage failure during error recording must not kill retries.
        await asyncio.sleep(max(60, interval_seconds))


async def asks(
    session: AsyncSession,
    at: datetime,
    gift_id: UUID | None = None,
    multi_source_only: bool = False,
    collection_id: str | None = None,
    fresh_since: datetime | None = None,
) -> list[Ask]:
    rows = await latest_snapshots(
        session,
        at,
        gift_id,
        collection_id=collection_id,
        multi_source_only=multi_source_only,
        fresh_since=fresh_since,
    )
    evidence = await latest_evidence(
        session,
        at,
        gift_id,
        gift_ids=list({g.id for _, _, g in rows})
        if multi_source_only or fresh_since is not None
        else None,
        collection_id=collection_id,
    )
    states = {(e.source, e.source_listing_id, e.currency): e for e in evidence}
    attrs = await attributes(session, at, list({g.id for _, _, g in rows}))
    output = []
    for snapshot, listing, gift in rows:
        state = states.get((listing.source, listing.source_listing_id, snapshot.currency))
        # A status for a different historical observation cannot authorize today's ask.
        same_snapshot = state and state.identity_evidence.get("source_snapshot_id") == str(
            snapshot.id
        )
        if snapshot.status != "listed" or snapshot.price is None or snapshot.price < 0:
            continue
        output.append(
            Ask(
                gift.id,
                listing.source,
                listing.source_listing_id,
                gift.collection_id,
                gift.number,
                snapshot.currency,
                snapshot.price,
                snapshot.observed_at,
                snapshot.ingested_at,
                state.status if same_snapshot and state else UNRESOLVED,
                attrs.get(gift.id, {}).get(listing.source, {}),
                True,
            )
        )
    return output
