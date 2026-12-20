"""Bounded causal readers; this layer does not call a marketplace."""

import hashlib
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

from sqlalchemy import String, Uuid, column, select, true, values
from sqlalchemy.dialects.postgresql import insert

from app.domain import utcnow
from app.flip.models import FlipPolicy, SaleFact
from app.flip.storage import FlipArtifact
from app.identity.models import IdentityEvidence
from app.models import GiftAttribute, Listing, MarketplaceEvidence
from app.repository import analytics_data


async def append_artifact(
    session,
    *,
    key: UUID,
    kind: str,
    payload: dict,
    observed_at: datetime,
    gift_id=None,
    collection_id=None,
    parent_id=None,
    version="flip-intelligence-v1",
) -> bool:
    now = utcnow()
    if observed_at > now:
        raise ValueError("flip_future_artifact_clock")
    row = await session.execute(
        insert(FlipArtifact)
        .values(
            id=key,
            kind=kind,
            gift_id=gift_id,
            collection_id=collection_id,
            parent_id=parent_id,
            version=version,
            payload=payload,
            observed_at=observed_at,
            ingested_at=now,
        )
        .on_conflict_do_nothing(index_elements=[FlipArtifact.id])
        .returning(FlipArtifact.id)
    )
    return row.scalar_one_or_none() is not None


async def artifacts(session, kind, at, limit=100):
    if not 1 <= limit <= 200:
        raise ValueError("flip_reader_capacity")
    return (
        await session.scalars(
            select(FlipArtifact)
            .where(
                FlipArtifact.kind == kind,
                FlipArtifact.observed_at <= at,
                FlipArtifact.ingested_at <= at,
            )
            .order_by(
                FlipArtifact.observed_at.desc(),
                FlipArtifact.ingested_at.desc(),
                FlipArtifact.id.desc(),
            )
            .limit(limit)
        )
    ).all()


async def facts_at(session, collection_id: str, at: datetime, policy: FlipPolicy):
    rows = (
        await session.scalars(
            select(MarketplaceEvidence)
            .where(
                MarketplaceEvidence.collection_id == collection_id,
                MarketplaceEvidence.kind.in_(("history_sold", "verification")),
                MarketplaceEvidence.event_at >= at - timedelta(days=policy.lookback_days),
                MarketplaceEvidence.event_at <= at,
                MarketplaceEvidence.observed_at <= at,
                MarketplaceEvidence.ingested_at <= at,
            )
            .order_by(MarketplaceEvidence.event_at.desc(), MarketplaceEvidence.id.desc())
            .limit(policy.max_evidence_rows + 1)
        )
    ).all()
    # An overflow is visible; this does not claim a complete transaction universe.
    partial = len(rows) > policy.max_evidence_rows
    rows = rows[: policy.max_evidence_rows]
    addresses = list({r.source_asset_id for r in rows if r.source_asset_id})
    if not rows:
        return (), {
            "partial": False,
            "rows": 0,
            "coverage_complete": False,
            "verified_execution_prices": 0,
        }
    subjects = values(column("address", String()), name="subjects").data(
        [(a,) for a in sorted(addresses)]
    )
    latest = (
        select(
            IdentityEvidence.source_gift_id,
            IdentityEvidence.canonical_gift_id,
            IdentityEvidence.status,
            IdentityEvidence.observed_at,
            IdentityEvidence.ingested_at,
        )
        .where(
            IdentityEvidence.source == "getgems",
            IdentityEvidence.source_gift_id == subjects.c.address,
            IdentityEvidence.observed_at <= at,
            IdentityEvidence.ingested_at <= at,
        )
        .order_by(
            IdentityEvidence.observed_at.desc(),
            IdentityEvidence.ingested_at.desc(),
            IdentityEvidence.id.desc(),
        )
        .limit(1)
        .lateral("latest_proof")
    )
    proofs = (
        await session.execute(select(latest).select_from(subjects.join(latest, true())))
    ).all()
    proof_by_address = {p.source_gift_id: p for p in proofs}
    gift_ids = sorted(
        {
            p.canonical_gift_id
            for p in proofs
            if p.status == "CANONICAL_CONFIRMED" and p.canonical_gift_id
        },
        key=str,
    )
    attribute_rows = []
    if gift_ids:
        pairs = values(column("gift", Uuid()), column("kind", String()), name="pairs").data(
            [(g, k) for g in gift_ids for k in ("model", "backdrop", "symbol")]
        )
        attribute = (
            select(
                GiftAttribute.gift_id,
                GiftAttribute.kind,
                GiftAttribute.name,
                GiftAttribute.observed_at,
                GiftAttribute.ingested_at,
            )
            .where(
                GiftAttribute.gift_id == pairs.c.gift,
                GiftAttribute.kind == pairs.c.kind,
                GiftAttribute.source == "getgems",
                GiftAttribute.observed_at <= at,
                GiftAttribute.ingested_at <= at,
            )
            .order_by(GiftAttribute.observed_at.desc(), GiftAttribute.ingested_at.desc())
            .limit(1)
            .lateral("latest_attribute")
        )
        attribute_rows = (
            await session.execute(select(attribute).select_from(pairs.join(attribute, true())))
        ).all()
    attrs_by_gift: dict = {}
    for a in attribute_rows:
        attrs_by_gift.setdefault(a.gift_id, []).append(a)
    result = []
    for row in rows:
        proof = proof_by_address.get(row.source_asset_id)
        confirmed = proof and proof.status == "CANONICAL_CONFIRMED"
        gift_id = proof.canonical_gift_id if confirmed and proof else None
        # The latest proof cannot resolve an original explicit identity conflict.
        if row.payload.get("canonical_identity_conflict") is True:
            gift_id = None
        attrs = {}
        attrs_at = None
        if gift_id:
            attributes = attrs_by_gift.get(gift_id, [])
            attrs = {a.kind: a.name for a in attributes}
            attrs_at = max((max(a.observed_at, a.ingested_at) for a in attributes), default=None)
        data = row.payload.get("data", {}).get("typeData", {})
        currency, price = None, None
        if row.source == "getgems" and data.get("currency") in ("TON", "XTR"):
            currency = data["currency"]
            try:
                if currency == "TON" and data.get("priceNano") is not None:
                    price = Decimal(str(data["priceNano"])) / 1_000_000_000
                elif data.get("price") is not None:
                    price = Decimal(str(data["price"]))
                if price is not None and (not price.is_finite() or price <= 0):
                    price = None
            except (InvalidOperation, ValueError):
                price = None
        status = row.payload.get("verification_status")
        evidence_type: Literal["provider_claim", "execution", "transfer", "unavailable"] = (
            "provider_claim"
            if row.source == "getgems"
            else (
                "execution"
                if status == "EXECUTION_VERIFIED"
                else "transfer"
                if status == "NFT_TRANSFER_VERIFIED"
                else "unavailable"
            )
        )
        # Current TONAPI policy does not certify a price. Never infer one from attached value.
        result.append(
            SaleFact(
                evidence_id=str(row.id),
                logical_id=row.payload.get(
                    "provider_event_key", row.payload.get("provider_candidate_id", row.record_key)
                ),
                gift_id=str(gift_id) if gift_id else None,
                collection_id=row.collection_id,
                source=row.source,
                event_at=row.event_at,
                observed_at=row.observed_at,
                ingested_at=row.ingested_at,
                identity_known_at=max(proof.observed_at, proof.ingested_at)
                if gift_id and proof
                else None,
                currency=currency,
                price=price,
                evidence_type=evidence_type,
                attributes=attrs,
                attributes_known_at=attrs_at,
                verification_status=status,
                buyer_fingerprint=hashlib.sha256(row.payload["buyer_address"].encode()).hexdigest()
                if evidence_type == "execution"
                and isinstance(row.payload.get("buyer_address"), str)
                else None,
                seller_fingerprint=hashlib.sha256(
                    row.payload["seller_address"].encode()
                ).hexdigest()
                if evidence_type == "execution"
                and isinstance(row.payload.get("seller_address"), str)
                else None,
            )
        )
    return tuple(result), {
        "partial": partial,
        "rows": len(rows),
        "coverage_complete": False,
        "verified_execution_prices": 0,
        "reason": "bounded_observed_evidence_not_complete_sales_history",
    }


async def context(session, listing_id: UUID, at: datetime, policy: FlipPolicy):
    listing = await session.get(Listing, listing_id)
    if not listing:
        raise LookupError("listing_unknown")
    data = await analytics_data(
        session,
        listing.collection_id,
        listing.currency,
        at,
        compact_attributes=True,
        attribute_stale_after_seconds=policy.analytics.stale_after_seconds,
    )
    facts, coverage = await facts_at(session, listing.collection_id, at, policy)
    coverage["attribute_scope"] = (
        "fresh_quotes_only_stale_quotes_retained_without_attribute_enrichment"
    )
    return data, facts, coverage
