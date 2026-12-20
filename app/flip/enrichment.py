"""Small metadata enrichment inside the existing Getgems collector/rate limiter."""

import hashlib
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.domain import utcnow
from app.flip.storage import FlipArtifact
from app.flip.visual import extract_features, resolve_image
from app.models import GiftAlias, MarketplaceCheckpoint
from app.repository import save_market_checkpoint


async def enrich_one(adapter, sessions) -> dict:
    """At most one new canonical image per existing evidence cycle. No new collector."""
    at = utcnow()
    async with sessions.begin() as session:
        checkpoint = await session.get(MarketplaceCheckpoint, ("getgems", "visual_cursor"))
        cursor = checkpoint.state.get("alias_id") if checkpoint else None
        has_asset = (
            select(FlipArtifact.id)
            .where(
                FlipArtifact.kind == "visual_asset",
                FlipArtifact.gift_id == GiftAlias.gift_id,
                FlipArtifact.observed_at > at - timedelta(hours=6),
            )
            .exists()
        )
        # Immutable confirmed identity is checked again after metadata retrieval.
        base = (
            select(GiftAlias.id, GiftAlias.gift_id, GiftAlias.source_gift_id)
            .where(GiftAlias.source == "getgems", ~has_asset)
            .order_by(GiftAlias.id)
            .limit(1)
        )
        candidate = (
            await session.execute(base.where(GiftAlias.id > UUID(cursor)) if cursor else base)
        ).first()
        if not candidate and cursor:
            candidate = (await session.execute(base)).first()
        if not candidate:
            return {"status": "NO_UNCACHED_CANONICAL_GIFT"}
        await save_market_checkpoint(
            session, "getgems", "visual_cursor", {"alias_id": str(candidate.id)}, at
        )
        from app.flip.visual import confirmed_identity

        try:
            await confirmed_identity(session, candidate.gift_id, candidate.source_gift_id, at)
        except ValueError:
            return {"status": "CANONICAL_IDENTITY_UNVERIFIED"}
    result = await adapter.client.read("/v1/nft/" + candidate.source_gift_id)
    if result["status"] != "OK":
        return {"status": "METADATA_READ_UNAVAILABLE", "code": result["status"]}
    payload = result.get("payload", {})
    if payload.get("success") is not True or not isinstance(payload.get("response"), dict):
        return {"status": "METADATA_CONTRACT_UNAVAILABLE"}
    # All image bytes/descriptors live outside listing snapshots.
    cache = Path(".local-runtime/visual-assets")
    item = payload["response"]
    revision = hashlib.sha256(
        json.dumps({k: item.get(k) for k in ("image", "attributes")}, sort_keys=True).encode()
    ).hexdigest()
    async with sessions.begin() as session:
        asset, new_asset = await resolve_image(
            session,
            candidate.gift_id,
            candidate.source_gift_id,
            payload["response"],
            utcnow(),
            cache_dir=cache,
            metadata_version="getgems-image-v1:" + revision,
        )
        descriptor, new_descriptor = await extract_features(session, asset, cache_dir=cache)
    return {
        "status": "DESCRIPTIVE_FEATURES_AVAILABLE",
        "assets_added": int(new_asset),
        "descriptors_added": int(new_descriptor),
        "gift_id": str(candidate.gift_id),
        "descriptor_id": str(descriptor.id),
        "aesthetic_premium": "INSUFFICIENT_HISTORY",
    }
