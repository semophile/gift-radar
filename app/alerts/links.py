"""Bounded current canonical links. No source IO and no guessed marketplace IDs."""

import asyncio
import re
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import or_, select, text

from app.adapters.listing_links import exact_url
from app.alerts.urls import gift_url
from app.analytics.models import Policy
from app.domain import utcnow
from app.identity.models import IdentityEvidence
from app.models import CollectionAlias, Gift, GiftAlias, Listing, ListingSnapshot

GETGEMS_ROUTE_VERSION = "getgems-collection-item-browser-verified-20261015-v1"
# Exact official item pages verified against collected confirmed identities for
# Fresh Socks #17201 (offchain) and Snoop Dogg #269296 (onchain). See evidence docs.
FRIENDLY = re.compile(r"[EU]Q[A-Za-z0-9_-]{46}$")
HOSTS = {
    "getgems": {"getgems.io"},
    "portals": {"portal-market.com", "portals.market"},
    "tonnel": {"marketplace.tonnel.network"},
    "telegram": {"t.me"},
}


def source_url(value, source, native_id, gift):
    if source == "tonnel":
        return exact_url(value, source, native_id)
    url = gift_url(value)
    if not url or urlsplit(url).hostname not in HOSTS.get(source, set()):
        return None
    path = urlsplit(url).path
    if source == "telegram":
        slug = path.removeprefix("/nft/")
        if not gift.telegram_slug or slug.lower() != gift.telegram_slug.lower():
            return None
    elif native_id not in path.split("/"):
        return None
    return url


async def current(session, gift_id, at, *, stale_seconds=None):
    gift = await session.get(Gift, UUID(str(gift_id)))
    if not gift or not gift.collection_verified:
        return {"as_of": at.isoformat(), "items": [], "reason": "IDENTITY_UNVERIFIED"}
    age = Policy().stale_after_seconds if stale_seconds is None else stale_seconds
    listings = (
        await session.scalars(
            select(Listing).where(Listing.gift_id == gift.id).order_by(Listing.id).limit(51)
        )
    ).all()
    aliases = (
        await session.scalars(select(GiftAlias).where(GiftAlias.gift_id == gift.id).limit(201))
    ).all()
    items = []
    excluded = []
    conflict = False
    for listing in listings[:50]:
        if listing.source not in HOSTS:
            continue
        native = [
            a.source_gift_id
            for a in aliases
            if a.source == listing.source
            and listing.source_listing_id
            in (a.source_gift_id, a.source_gift_id + ":" + listing.currency)
        ]
        native = list(dict.fromkeys([listing.source_listing_id, *native]))
        # Do not filter by canonical_id here: a later conflicting/reassigned proof
        # must not be hidden behind an older proof for the requested gift.
        proof = await session.scalar(
            select(IdentityEvidence)
            .where(
                IdentityEvidence.source == listing.source,
                or_(
                    IdentityEvidence.source_listing_id == listing.source_listing_id,
                    IdentityEvidence.source_gift_id.in_(native),
                ),
                IdentityEvidence.observed_at <= at,
                IdentityEvidence.ingested_at <= at,
            )
            .order_by(
                IdentityEvidence.observed_at.desc(),
                IdentityEvidence.ingested_at.desc(),
                IdentityEvidence.id.desc(),
            )
            .limit(1)
        )
        if proof and (
            proof.status == "CANONICAL_CONFLICT"
            or (proof.canonical_gift_id is not None and proof.canonical_gift_id != gift.id)
        ):
            conflict = True
            continue
        if not proof or proof.status != "CANONICAL_CONFIRMED" or proof.canonical_gift_id != gift.id:
            excluded.append({"source": listing.source, "reason": "IDENTITY_UNVERIFIED"})
            continue
        quote = await session.scalar(
            select(ListingSnapshot)
            .where(
                ListingSnapshot.listing_id == listing.id,
                ListingSnapshot.observed_at <= at,
                ListingSnapshot.ingested_at <= at,
            )
            .order_by(
                ListingSnapshot.observed_at.desc(),
                ListingSnapshot.ingested_at.desc(),
                ListingSnapshot.id.desc(),
            )
            .limit(1)
        )
        if (
            not quote
            or quote.status != "listed"
            or quote.price is None
            or quote.observed_at < at - timedelta(seconds=age)
        ):
            excluded.append({"source": listing.source, "reason": "NO_CURRENT_LISTING"})
            continue
        address = proof.source_gift_id
        url = source_url(quote.listing_url, listing.source, address, gift)
        basis = "persisted_listing_url"
        if not url:
            # Exact stored identity source URL is acceptable only for this same
            # immutable quote, not an unrelated/older catalogue observation.
            if proof.identity_evidence.get("source_snapshot_id") == str(quote.id):
                url = source_url(proof.source_url, listing.source, address, gift)
                basis = "persisted_verified_identity_url"
        if not url and listing.source == "getgems" and FRIENDLY.fullmatch(address):
            provenance = quote.provenance or {}
            mapping = await session.scalar(
                select(CollectionAlias)
                .where(
                    CollectionAlias.source == "getgems",
                    CollectionAlias.collection_id == gift.collection_id,
                    CollectionAlias.source_collection_id == provenance.get("source_collection_id"),
                    CollectionAlias.created_at <= at,
                )
                .limit(1)
            )
            if (
                mapping
                and FRIENDLY.fullmatch(mapping.source_collection_id)
                and mapping.mapping_evidence == provenance.get("mapping_evidence")
                and address in native
            ):
                url = (
                    "https://getgems.io/collection/" + mapping.source_collection_id + "/" + address
                )
                basis = GETGEMS_ROUTE_VERSION
        if not url:
            excluded.append({"source": listing.source, "reason": "EXACT_URL_UNAVAILABLE"})
            continue
        items.append(
            {
                "source": listing.source,
                "url": url,
                "gift_id": str(gift.id),
                "listing_id": str(listing.id),
                "snapshot_id": str(quote.id),
                "identity_id": str(proof.id),
                "ask": str(quote.price),
                "currency": quote.currency,
                "observed_at": quote.observed_at.isoformat(),
                "ingested_at": quote.ingested_at.isoformat(),
                "basis": basis,
            }
        )
    if conflict:
        return {"as_of": at.isoformat(), "items": [], "reason": "IDENTITY_CONFLICT"}
    # Keep one cheapest observed ask per source/currency; never compare TON to XTR.
    from decimal import Decimal

    chosen: dict[tuple[str, str], dict] = {}
    for item in items:
        key = (item["source"], item["currency"])
        if key not in chosen or Decimal(item["ask"]) < Decimal(chosen[key]["ask"]):
            chosen[key] = item
    canonical_url = None
    # A verified historical Telegram gift page may still open the exact gift,
    # but it is NOT a current native listing and carries no current price.
    if gift.telegram_slug:
        candidates = (
            await session.scalars(
                select(IdentityEvidence)
                .where(
                    IdentityEvidence.source == "telegram",
                    IdentityEvidence.canonical_gift_id == gift.id,
                    IdentityEvidence.source_url.is_not(None),
                    IdentityEvidence.observed_at <= at,
                    IdentityEvidence.ingested_at <= at,
                )
                .order_by(IdentityEvidence.observed_at.desc(), IdentityEvidence.ingested_at.desc())
                .limit(5)
            )
        ).all()
        for candidate in candidates:
            latest = await session.scalar(
                select(IdentityEvidence)
                .where(
                    IdentityEvidence.source == "telegram",
                    IdentityEvidence.source_gift_id == candidate.source_gift_id,
                    IdentityEvidence.observed_at <= at,
                    IdentityEvidence.ingested_at <= at,
                )
                .order_by(IdentityEvidence.observed_at.desc(), IdentityEvidence.ingested_at.desc())
                .limit(1)
            )
            if (
                latest
                and latest.status == "CANONICAL_CONFIRMED"
                and latest.canonical_gift_id == gift.id
            ):
                canonical_url = source_url(
                    candidate.source_url, "telegram", candidate.source_gift_id, gift
                )
                if canonical_url:
                    break
    return {
        "as_of": at.isoformat(),
        "items": list(chosen.values()),
        "canonical_url": canonical_url,
        "excluded": excluded,
        "partial": len(listings) > 50 or len(aliases) > 200,
    }


async def originating(session, snapshot, at):
    """Exact current source listing; cross-market canonical matching is optional."""
    listing = await session.get(Listing, UUID(snapshot["listing_id"]))
    if (
        not listing
        or str(listing.gift_id) != snapshot["gift_id"]
        or listing.source != snapshot.get("market")
    ):
        return None
    gift = await session.get(Gift, listing.gift_id)
    quote = await session.scalar(
        select(ListingSnapshot)
        .where(
            ListingSnapshot.listing_id == listing.id,
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
        )
        .order_by(
            ListingSnapshot.observed_at.desc(),
            ListingSnapshot.ingested_at.desc(),
            ListingSnapshot.id.desc(),
        )
        .limit(1)
    )
    age = snapshot.get("freshness_seconds")
    age = Policy().stale_after_seconds if age is None else age
    if (
        not gift
        or not quote
        or quote.status != "listed"
        or quote.price is None
        or quote.observed_at < at - timedelta(seconds=age)
        or quote.currency != snapshot.get("currency")
        or quote.price != Decimal(str(snapshot["ask"]))
    ):
        return None
    aliases = (
        await session.scalars(
            select(GiftAlias)
            .where(GiftAlias.gift_id == gift.id, GiftAlias.source == listing.source)
            .limit(201)
        )
    ).all()
    native = [
        listing.source_listing_id,
        *[
            a.source_gift_id
            for a in aliases
            if listing.source_listing_id
            in (a.source_gift_id, a.source_gift_id + ":" + listing.currency)
        ],
    ]
    proof = await session.scalar(
        select(IdentityEvidence)
        .where(
            IdentityEvidence.source == listing.source,
            or_(
                IdentityEvidence.source_listing_id == listing.source_listing_id,
                IdentityEvidence.source_gift_id.in_(native),
            ),
            IdentityEvidence.observed_at <= at,
            IdentityEvidence.ingested_at <= at,
        )
        .order_by(
            IdentityEvidence.observed_at.desc(),
            IdentityEvidence.ingested_at.desc(),
            IdentityEvidence.id.desc(),
        )
        .limit(1)
    )
    if proof and (
        proof.status == "CANONICAL_CONFLICT"
        or (proof.canonical_gift_id is not None and proof.canonical_gift_id != gift.id)
    ):
        return None
    url = next(
        (u for n in native if (u := source_url(quote.listing_url, listing.source, n, gift))), None
    )
    if not url:
        return None
    return dict(
        source=listing.source,
        url=url,
        gift_id=str(gift.id),
        listing_id=str(listing.id),
        snapshot_id=str(quote.id),
        ask=str(quote.price),
        currency=quote.currency,
        observed_at=quote.observed_at.isoformat(),
        ingested_at=quote.ingested_at.isoformat(),
        basis="persisted_originating_listing_url",
    )


async def optional_context(sessions, snapshot):
    primary = None
    at = utcnow()
    try:
        async with asyncio.timeout(1.5), sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='750ms'"))
            primary = await originating(session, snapshot, at)
    except Exception:
        pass  # Missing optional URL must never change alert eligibility.
    try:
        async with asyncio.timeout(1.5), sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='750ms'"))
            context = await current(
                session,
                snapshot["gift_id"],
                at,
                stale_seconds=snapshot.get("freshness_seconds"),
            )
    except Exception:
        context = {"as_of": at.isoformat(), "items": [], "reason": "LINK_READ_UNAVAILABLE"}
    if primary:
        context["items"] = [
            primary,
            *[i for i in context.get("items", []) if i["listing_id"] != primary["listing_id"]],
        ]
    elif not any(
        i.get("listing_id") == snapshot.get("listing_id") for i in context.get("items", [])
    ):
        context["source_link_reason"] = "source_link_unavailable"
    return context
