"""Coverage diagnostics use knowledge clocks; observations are not sale events."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import String, cast, func, literal, select, text, true

from app.models import (
    Gift,
    GiftAlias,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    OwnerObservation,
    ProviderValueSnapshot,
)


async def coverage(session, at: datetime, *, detailed: bool = False) -> dict:
    # The literal predicate is constant application code, matching the partial
    # covering index even when PostgreSQL switches to a generic prepared plan.
    official_history = (
        select(literal(True).label("present"))
        .select_from(Listing)
        .join(ListingSnapshot, ListingSnapshot.listing_id == Listing.id)
        .where(
            Listing.gift_id == Gift.id,
            Listing.source == "telegram",
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
            text(
                r"listing_snapshots.listing_url ~ "
                r"'^https://t\.me/nft/[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$'"
            ),
        )
        .limit(1)
        .correlate(Gift)
        .lateral()
    )
    eligible = (
        select(Gift.id, Gift.collection_id)
        .join(GiftAlias, GiftAlias.gift_id == Gift.id)
        .join(official_history, true())
        .where(
            Gift.collection_verified.is_(True),
            GiftAlias.source == "telegram",
            GiftAlias.source_gift_id == Gift.telegram_gift_id,
            Gift.telegram_slug.op("~")(r"^[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$"),
            func.split_part(Gift.telegram_slug, "-", 2) == cast(Gift.number, String),
        )
        .distinct()
        .subquery()
    )
    polls = (
        select(
            ProviderValueSnapshot.gift_id,
            func.count().label("polls"),
            func.max(ProviderValueSnapshot.observed_at).label("latest"),
        )
        .where(ProviderValueSnapshot.observed_at <= at, ProviderValueSnapshot.ingested_at <= at)
        .group_by(ProviderValueSnapshot.gift_id)
        .subquery()
    )
    known, covered, eligible_polls = (
        await session.execute(
            select(
                func.count(eligible.c.id),
                func.count(polls.c.gift_id),
                func.coalesce(func.sum(polls.c.polls), 0),
            )
            .select_from(eligible)
            .outerjoin(polls, polls.c.gift_id == eligible.c.id)
        )
    ).one()
    owner_count = await session.scalar(
        select(func.count(func.distinct(OwnerObservation.gift_id))).where(
            OwnerObservation.observed_at <= at, OwnerObservation.ingested_at <= at
        )
    )
    result = {
        "as_of": at,
        "known_verified_gifts": known,
        "observed_unique_gifts": covered,
        "owner_unique_gifts": owner_count,
        "remaining_unobserved_gifts": max(0, known - covered),
        "coverage_fraction": Decimal(covered) / known if known else None,
        "eligible_value_polls": int(eligible_polls),
        "repeat_value_polls": max(0, int(eligible_polls) - covered),
        "basis": "verified_telegram_identity_with_listing_history_known_at_cutoff",
        "market_complete": False,
        "observations_are_not_sales": True,
    }
    if not detailed:
        return result
    collection_rows = (
        (
            await session.execute(
                select(
                    eligible.c.collection_id,
                    func.count(eligible.c.id).label("known_gifts"),
                    func.count(polls.c.gift_id).label("observed_gifts"),
                )
                .select_from(eligible)
                .outerjoin(polls, polls.c.gift_id == eligible.c.id)
                .group_by(eligible.c.collection_id)
                .order_by(eligible.c.collection_id)
            )
        )
        .mappings()
        .all()
    )
    sources = (
        select(Listing.gift_id, Listing.source)
        .join(ListingSnapshot, ListingSnapshot.listing_id == Listing.id)
        .where(
            Listing.gift_id.in_(select(eligible.c.id)),
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
        )
        .distinct()
        .subquery()
    )
    source_rows = (
        (
            await session.execute(
                select(
                    sources.c.source,
                    func.count().label("known_gifts"),
                    func.count(polls.c.gift_id).label("observed_gifts"),
                )
                .select_from(sources)
                .outerjoin(polls, polls.c.gift_id == sources.c.gift_id)
                .group_by(sources.c.source)
                .order_by(sources.c.source)
            )
        )
        .mappings()
        .all()
    )
    ranked_attrs = (
        select(
            GiftAttribute.gift_id,
            GiftAttribute.kind,
            GiftAttribute.name,
            func.row_number()
            .over(
                partition_by=(GiftAttribute.gift_id, GiftAttribute.kind),
                order_by=(GiftAttribute.observed_at.desc(), GiftAttribute.ingested_at.desc()),
            )
            .label("rank"),
        )
        .where(
            GiftAttribute.source == "telegram",
            GiftAttribute.gift_id.in_(select(eligible.c.id)),
            GiftAttribute.observed_at <= at,
            GiftAttribute.ingested_at <= at,
        )
        .subquery()
    )
    attr_rows = (
        (
            await session.execute(
                select(
                    ranked_attrs.c.kind,
                    ranked_attrs.c.name,
                    func.count().label("known_gifts"),
                    func.count(polls.c.gift_id).label("observed_gifts"),
                )
                .select_from(ranked_attrs)
                .outerjoin(polls, polls.c.gift_id == ranked_attrs.c.gift_id)
                .where(ranked_attrs.c.rank == 1)
                .group_by(ranked_attrs.c.kind, ranked_attrs.c.name)
                .order_by(ranked_attrs.c.kind, ranked_attrs.c.name)
                .limit(201)
            )
        )
        .mappings()
        .all()
    )
    result.update(
        collections=[dict(row) for row in collection_rows],
        sources=[dict(row) for row in source_rows],
        attributes=[dict(row) for row in attr_rows[:200]],
        attributes_truncated=len(attr_rows) > 200,
        largest_collection_share=Decimal(
            max((r["observed_gifts"] for r in collection_rows), default=0)
        )
        / covered
        if covered
        else None,
        source_counts_overlap_same_gift=True,
    )
    return result
