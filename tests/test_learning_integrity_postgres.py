"""Causal regressions at the native database boundary, not only in-memory vectors."""

# ruff: noqa: F811
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.domain import utcnow
from app.learning.api import router
from app.learning.features import frames
from app.learning.models import FEATURE_SET
from app.models import LearningArtifact, ListingSnapshot
from app.repository import (
    analytics_data,
    learning_artifacts,
    persist_learning,
    persist_market_evidence,
)
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401
from tests.test_learning import learning_data, learning_policy, learning_rows, trained  # noqa: F401

pytestmark = pytest.mark.integration


async def test_late_attribute_cannot_erase_an_earlier_vector_in_historical_window(
    seeded, learning_policy
):
    from app.analytics.engine import View
    from app.models import GiftAttribute

    _, sessions, _, data = seeded
    cutoff = max(q.observed_at for q in data.quotes)
    quote = next(
        q for q in reversed(data.quotes) if q.collection_id == "42" and q.source == "portals"
    )
    start = min(q.observed_at for q in data.quotes)
    async with sessions() as s:
        before = await analytics_data(s, "42", "TON", cutoff, start, compact_attributes=True)
    old_attrs = View(before, "42", "TON", cutoff).attrs
    assert old_attrs[quote.listing_id]["model"].name == "Ruby"
    async with sessions.begin() as s:
        s.add(
            GiftAttribute(
                gift_id=quote.gift_id,
                source=quote.source,
                kind="model",
                source_id="late-model",
                name="Discovered later",
                observed_at=quote.observed_at - timedelta(microseconds=1),
                ingested_at=cutoff + timedelta(hours=1),
            )
        )
    async with sessions() as s:
        later = await analytics_data(
            s, "42", "TON", cutoff + timedelta(hours=2), start, compact_attributes=True
        )
    assert View(later, "42", "TON", cutoff).attrs == old_attrs
    assert frames(later, "42", "TON", cutoff, learning_policy) == frames(
        before, "42", "TON", cutoff, learning_policy
    )


async def test_late_sold_transfer_receipt_cannot_alter_old_features_or_frozen_forecast(
    seeded, learning_policy
):
    _, sessions, _, data = seeded
    cutoff = max(q.observed_at for q in data.quotes)
    async with sessions() as session:
        baseline = await analytics_data(session, "42", "TON", cutoff)
    before = frames(baseline, "42", "TON", cutoff, learning_policy)
    # Source event is old; its knowledge is acquired only NOW.
    for source, kind in [("getgems", "history_sold"), ("tonapi", "verification")]:
        async with sessions.begin() as session:
            await persist_market_evidence(
                session,
                [
                    {
                        "source": source,
                        "kind": kind,
                        "record_key": "synthetic-late-" + source,
                        "observed_at": utcnow(),
                        "ingested_at": utcnow(),
                        "event_at": cutoff - timedelta(minutes=1),
                        "payload": {
                            "verification_status": "NFT_TRANSFER_VERIFIED",
                            "learning_sale_label_eligible": False,
                        },
                    }
                ],
            )
    async with sessions() as session:
        after = await analytics_data(session, "42", "TON", cutoff)
        assert await session.scalar(select(func.count()).select_from(LearningArtifact)) == 0
    assert frames(after, "42", "TON", cutoff, learning_policy) == before


async def test_readiness_asof_metadata_only_and_zero_mutation(seeded, trained):
    _, sessions, _, _ = seeded
    now = utcnow() - timedelta(seconds=3)
    report = trained.model_copy(update={"as_of": now, "collection_id": "42"})
    async with sessions.begin() as session:
        await persist_learning(session, "model", report.model_dump(mode="json"))
    async with sessions() as session:
        full = await learning_artifacts(session, "model", utcnow(), limit=1)
        compact = await learning_artifacts(session, "model", utcnow(), limit=1, metadata_only=True)
        assert "model_json" in full[0]["result"] and "model_json" not in compact[0]["result"]
        assert full[0]["result"]["model_sha256"] == compact[0]["result"]["model_sha256"]
        before = await session.scalar(select(func.count()).select_from(ListingSnapshot))
    api = FastAPI()
    api.include_router(router(sessions))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://test"
    ) as c:
        current = await c.get("/learning/readiness")
        assert current.status_code == 200
        assert current.json()["items"][0]["feature_set"] == FEATURE_SET
        assert current.json()["items"][0]["blockers"]
        old = await c.get(
            "/learning/readiness", params={"as_of": (now - timedelta(seconds=1)).isoformat()}
        )
        assert old.json()["items"] == []
        drift = await c.get("/learning/drift", params={"model_id": report.id})
        assert drift.json()["status"] == "INSUFFICIENT_DATA"
    async with sessions() as session:
        assert before == await session.scalar(select(func.count()).select_from(ListingSnapshot))
        assert await session.scalar(select(func.count()).select_from(LearningArtifact)) == 1
