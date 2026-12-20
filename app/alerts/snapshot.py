"""Freeze only bounded known evidence and persisted URLs. Never alter a decision."""

import copy
from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from app.adapters.gift_imagery import image_url
from app.adapters.listing_links import exact_url
from app.alerts.render import gift_url
from app.flip.features import visual_neighbors
from app.flip.storage import FlipArtifact
from app.flip.visual import visual_facts
from app.models import CollectionRow, ListingSnapshot


def compact(payload):
    keys = (
        "id",
        "listing_id",
        "gift_id",
        "number",
        "collection_id",
        "market",
        "ask",
        "currency",
        "knowledge_cutoff",
        "observed_at",
        "ingested_at",
        "versions",
        "opportunity",
        "rarity",
        "serial",
        "visual",
        "liquidity",
        "competition",
        "manipulation",
        "comparables",
        "ask_comparables",
        "execution_eligibility",
        "policy",
    )
    s = copy.deepcopy({k: payload[k] for k in keys if k in payload})
    comparables = s.get("comparables", {})
    items = comparables.get("items", [])
    comparables["reported_items_count"] = len(items)
    comparables["items"] = sorted(
        items,
        key=lambda i: (
            not i.get("execution_price_verified", False),
            i.get("tier", "Z"),
            str(i.get("logical_id", "")),
        ),
    )[:5]
    s["notification_evidence_keys"] = [
        i.get("logical_id", i.get("evidence_id")) for i in items[:2000]
    ]
    if isinstance(s.get("ask_comparables", {}).get("comparables"), list):
        s["ask_comparables"].setdefault("sample_size", len(s["ask_comparables"]["comparables"]))
    for field in ("comparables", "outliers"):
        if isinstance(s.get("ask_comparables", {}).get(field), list):
            s["ask_comparables"][field] = s["ask_comparables"][field][:5]
    if isinstance(s.get("competition", {}).get("items"), list):
        s["competition"]["items"] = s["competition"]["items"][:5]
    return s


def native(payload):
    return payload.get("basis") == "getgems_provider_liquidity"


def freeze_native(payload):
    keys = (
        "id",
        "market",
        "basis",
        "engine",
        "version",
        "versions",
        "source_asset_id",
        "source_collection_id",
        "ask",
        "currency",
        "knowledge_cutoff",
        "observed_at",
        "ingested_at",
        "opportunity",
        "liquidity_decision",
        "liquidity",
        "provider_flow",
        "freshness_seconds",
        "policy",
        "display_name",
        "evidence_ids",
        "reference_price",
        "comparables",
        "evaluation",
        "context",
    )
    s = copy.deepcopy({k: payload[k] for k in keys if k in payload})
    s["listing_url"] = exact_url(payload.get("listing_url"), "getgems", s["source_asset_id"])
    s["notification_evidence_keys"] = s.get("evidence_ids", [])[:2000]
    s["freshness_seconds"] = s.get("freshness_seconds") or s.get("policy", {}).get(
        "analytics", {}
    ).get("stale_after_seconds")
    return s


async def freeze(session, row):
    if native(row.payload):
        return freeze_native(row.payload)
    s = compact(row.payload)
    collection = (
        await session.get(CollectionRow, s.get("collection_id")) if s.get("collection_id") else None
    )
    s["display_name"] = (
        collection.name if collection else None
    )  # Label only; never an identity join.
    s["freshness_seconds"] = s.get("policy", {}).get("analytics", {}).get("stale_after_seconds")
    cutoff = datetime.fromisoformat(s["knowledge_cutoff"])
    quote = await session.scalar(
        select(ListingSnapshot)
        .where(
            ListingSnapshot.listing_id == UUID(s["listing_id"]),
            ListingSnapshot.observed_at == datetime.fromisoformat(s["observed_at"]),
            ListingSnapshot.ingested_at <= cutoff,
        )
        .order_by(ListingSnapshot.ingested_at.desc(), ListingSnapshot.id.desc())
        .limit(1)
    )
    s["listing_url"] = gift_url(quote.listing_url) if quote else None
    rows = (
        (
            await session.execute(
                select(FlipArtifact.gift_id)
                .where(
                    FlipArtifact.kind == "visual_descriptor",
                    FlipArtifact.observed_at <= cutoff,
                    FlipArtifact.ingested_at <= cutoff,
                )
                .order_by(FlipArtifact.ingested_at.desc())
                .limit(200)
            )
        )
        .scalars()
        .all()
    )
    gift = UUID(s["gift_id"])
    ids = list(dict.fromkeys([gift, *[r for r in rows if r]]))
    facts = await visual_facts(session, ids, cutoff)
    target = next((v for v in facts if v.gift_id == str(gift)), None)
    s["visual_context"] = {
        "basis": "bounded_asof_color_read_model_not_a_price_premium",
        "neighbors": visual_neighbors(target, facts, cutoff, 5) if target else [],
    }
    if target:
        s["visual_context"].update(
            feature_version=target.feature_version,
            image_digest=target.image_digest,
            features=target.features,
            source_evidence_id=target.image_source_evidence_id,
        )
        asset = await session.get(FlipArtifact, UUID(target.image_source_evidence_id))
        if asset and max(asset.observed_at, asset.ingested_at) <= cutoff:
            try:
                s["visual_context"]["image_url"] = image_url(asset.payload.get("url"))
            except ValueError:
                pass
    return s
