"""IMAGE_RESOLUTION and VISUAL_FEATURE_EXTRACTION, never a learned price premium."""

import asyncio
import hashlib
import io
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import NAMESPACE_URL, UUID, uuid5

from PIL import Image, ImageOps
from sqlalchemy import select, text, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from app.adapters.gift_imagery import MAX_BYTES, fetch_image, image_url
from app.domain import utcnow
from app.flip.features import visual_features
from app.flip.models import VisualFact
from app.flip.storage import FlipArtifact
from app.identity.models import IdentityEvidence

FEATURE_VERSION = "rgb-hsv-histogram-v1"
DECODE_VERSION = "pillow-rgba-alpha-filter-exif-128-v1"


async def artifact_lock(session, value: str):
    key = int.from_bytes(hashlib.sha256(value.encode()).digest()[:8], "big", signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def cache_content(cache_dir: Path, content: bytes, digest: str) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / (digest + ".image")
    if not path.exists():
        try:
            with path.open("xb") as f:
                f.write(content)
        except FileExistsError:
            pass
    return path


def describe(content: bytes) -> dict:
    if not content or len(content) > MAX_BYTES:
        raise ValueError("visual_image_size_exceeded")
    with Image.open(io.BytesIO(content), formats=["PNG", "JPEG", "WEBP"]) as original:
        if original.width * original.height > 4_000_000 or min(original.size) < 1:
            raise ValueError("visual_image_dimensions_exceeded")
        if getattr(original, "is_animated", False):
            raise ValueError("visual_animation_requires_versioned_frame_policy")
        image = ImageOps.exif_transpose(original).convert("RGBA")
        image.thumbnail((128, 128), Image.Resampling.LANCZOS)
        rgba = cast(list[tuple[int, int, int, int]], list(image.get_flattened_data()))
        pixels = [(r, g, b) for r, g, b, a in rgba if a >= 128]
        if not pixels:
            raise ValueError("visual_image_transparent")
        features = visual_features(pixels)
        return {
            **features,
            "decode_version": DECODE_VERSION,
            "dimensions": list(original.size),
            "sample_pixels": len(pixels),
            "image_digest": hashlib.sha256(content).hexdigest(),
            "pixel_digest": features["image_digest"],
            "segmentation": "UNAVAILABLE_NO_MODEL_BACKDROP_MASKS",
        }


async def confirmed_identity(session, gift_id: UUID, address: str, at: datetime):
    proof = await session.scalar(
        select(IdentityEvidence)
        .where(
            IdentityEvidence.source == "getgems",
            IdentityEvidence.source_gift_id == address,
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
    if not proof or proof.status != "CANONICAL_CONFIRMED" or proof.canonical_gift_id != gift_id:
        raise ValueError("visual_canonical_identity_unverified")
    return proof


async def cached_asset(session, gift_id: UUID, url: str, metadata_version: str, at: datetime):
    key = uuid5(NAMESPACE_URL, f"visual_asset:{gift_id}:{url}:{metadata_version}")
    row = await session.get(FlipArtifact, key)
    return row if row and max(row.observed_at, row.ingested_at) <= at else None


async def resolve_image(
    session,
    gift_id: UUID,
    address: str,
    item: dict,
    metadata_observed_at: datetime,
    *,
    cache_dir: Path,
    metadata_version="getgems-nft-image-v1",
    transport=None,
):
    """Called by bounded enrichment only. Repeated quotes never call this transport."""
    if item.get("address") != address:
        raise ValueError("visual_metadata_address_mismatch")
    at = utcnow()
    if metadata_observed_at > at:
        raise ValueError("visual_metadata_clock_invalid")
    proof = await confirmed_identity(session, gift_id, address, at)
    url = image_url(item.get("image"))
    await artifact_lock(session, f"visual_asset:{gift_id}:{url}:{metadata_version}")
    # A provider image reference or explicit metadata revision is the stable visual identity.
    # A concurrent resolver may have committed while this transaction waited
    # for its advisory lock. Enrichment runs now, not at the pre-wait cutoff.
    asset = await cached_asset(session, gift_id, url, metadata_version, utcnow())
    if asset:
        return asset, False
    content = await fetch_image(url, transport)
    # Decode before accepting the asset. Never cache HTML/unsupported animations as images.
    features = await asyncio.to_thread(describe, content)
    digest = features["image_digest"]
    path = await asyncio.to_thread(cache_content, cache_dir, content, digest)
    now = utcnow()
    payload = {
        "stage": "IMAGE_RESOLUTION",
        "status": "RESOLVED",
        "source": "getgems",
        "source_asset_id": address,
        "url": url,
        "image_digest": digest,
        "cache_key": path.name,
        "metadata_version": metadata_version,
        "metadata_observed_at": metadata_observed_at.isoformat(),
        "identity_evidence_id": str(proof.id),
        "image_bytes": len(content),
    }
    key = uuid5(NAMESPACE_URL, f"visual_asset:{gift_id}:{url}:{metadata_version}")
    await session.execute(
        insert(FlipArtifact)
        .values(
            id=key,
            kind="visual_asset",
            gift_id=gift_id,
            version=metadata_version,
            observed_at=now,
            ingested_at=now,
            payload=payload,
        )
        .on_conflict_do_nothing(index_elements=[FlipArtifact.id])
    )
    return await session.get(FlipArtifact, key), True


async def extract_features(session, asset: FlipArtifact, *, cache_dir: Path):
    """One descriptor per content digest + extractor version, reusable across observations."""
    version = f"{FEATURE_VERSION}:{DECODE_VERSION}"
    key = uuid5(
        NAMESPACE_URL,
        f"visual_descriptor:{asset.gift_id}:{asset.payload['image_digest']}:{version}",
    )
    await artifact_lock(session, "visual_descriptor:" + str(key))
    old = await session.get(FlipArtifact, key)
    if old:
        return old, False
    path = cache_dir / (asset.payload["image_digest"] + ".image")
    content = await asyncio.to_thread(path.read_bytes)
    if hashlib.sha256(content).hexdigest() != asset.payload["image_digest"]:
        raise ValueError("visual_cache_digest_mismatch")
    features = await asyncio.to_thread(describe, content)
    now = utcnow()
    fact = VisualFact(
        gift_id=str(asset.gift_id),
        observed_at=now,
        ingested_at=now,
        image_digest=asset.payload["image_digest"],
        image_source_evidence_id=str(asset.id),
        feature_version=FEATURE_VERSION,
        vector=features["vector"],
        features=features,
    )
    await session.execute(
        insert(FlipArtifact)
        .values(
            id=key,
            kind="visual_descriptor",
            gift_id=asset.gift_id,
            parent_id=asset.id,
            version=version,
            observed_at=now,
            ingested_at=now,
            payload=fact.model_dump(mode="json"),
        )
        .on_conflict_do_nothing(index_elements=[FlipArtifact.id])
    )
    return await session.get(FlipArtifact, key), True


async def visual_facts(session, gift_ids: list[UUID], at: datetime) -> tuple[VisualFact, ...]:
    if len(gift_ids) > 500:
        raise ValueError("visual_reader_capacity")
    asset = aliased(FlipArtifact)
    proof = (
        select(IdentityEvidence.status, IdentityEvidence.canonical_gift_id)
        .where(
            IdentityEvidence.source == "getgems",
            IdentityEvidence.source_gift_id == asset.payload["source_asset_id"].as_string(),
            IdentityEvidence.observed_at <= at,
            IdentityEvidence.ingested_at <= at,
        )
        .order_by(
            IdentityEvidence.observed_at.desc(),
            IdentityEvidence.ingested_at.desc(),
            IdentityEvidence.id.desc(),
        )
        .limit(1)
        .lateral("visual_identity_asof")
    )
    rows = (
        await session.scalars(
            select(FlipArtifact)
            .join(asset, asset.id == FlipArtifact.parent_id)
            .join(proof, true())
            .where(
                FlipArtifact.kind == "visual_descriptor",
                FlipArtifact.gift_id.in_(gift_ids),
                FlipArtifact.observed_at <= at,
                FlipArtifact.ingested_at <= at,
                asset.kind == "visual_asset",
                asset.observed_at <= at,
                asset.ingested_at <= at,
                proof.c.status == "CANONICAL_CONFIRMED",
                proof.c.canonical_gift_id == FlipArtifact.gift_id,
            )
            .order_by(
                FlipArtifact.gift_id,
                FlipArtifact.observed_at.desc(),
                FlipArtifact.ingested_at.desc(),
                FlipArtifact.id.desc(),
            )
            .distinct(FlipArtifact.gift_id)
        )
    ).all()
    return tuple(VisualFact.model_validate(r.payload) for r in rows)
