# Imported PostgreSQL fixture is injected by pytest.
# ruff: noqa: F811
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.domain import utcnow
from app.getgems import history_fact, router
from app.getgems_resolution import (
    append_resolution,
    reconcile_late_candidates,
    resolution_as_of,
)
from app.identity.engine import CONFIRMED
from app.identity.models import IdentityEvidence
from app.models import (
    CollectionAlias,
    CollectionRow,
    Gift,
    Marketplace,
    MarketplaceEvidence,
    SystemEvent,
)
from app.repository import analytics_data, persist_market_evidence
from tests.test_getgems_postgres import event, evidence_storage  # noqa: F401

pytestmark = pytest.mark.integration


async def seed(sessions):
    at = utcnow() - timedelta(hours=1)
    async with sessions.begin() as s:
        s.add(Marketplace(id="getgems", name="Getgems"))
        s.add(CollectionRow(id="42", name="Fresh Socks"))
        await s.flush()
        s.add(
            CollectionAlias(
                source="getgems",
                source_collection_id="EQ" + "B" * 46,
                collection_id="42",
                mapping_evidence="synthetic_verified",
                created_at=at,
            )
        )
        gift = Gift(
            id=uuid4(),
            collection_id="42",
            number=42,
            collection_verified=True,
            canonical_key="verified:42:42",
        )
        s.add(gift)
        fact = history_fact(event(at), at, "/v1/nfts/history/gifts")
        fact.update(collection_id="42", ingested_at=at, id=uuid4())
        await persist_market_evidence(s, [fact])
    async with sessions() as s:
        row = await s.get(MarketplaceEvidence, fact["id"])
    return at, gift, row


async def test_late_identity_has_both_clocks_preserves_raw_and_training(evidence_storage):
    _, sessions, _ = evidence_storage
    t0, gift, event_row = await seed(sessions)
    t1 = t0 + timedelta(minutes=10)
    original_payload = dict(event_row.payload)
    async with sessions.begin() as s:
        assert await append_resolution(s, event_row, gift, t1)
        assert not await append_resolution(s, event_row, gift, t1)
    async with sessions() as s:
        assert (await resolution_as_of(s, event_row, t0))["status"] == "unresolved"
        # Observed resolution at t1 is insufficient before actual ingestion.
        assert (await resolution_as_of(s, event_row, t1))["status"] == "unresolved"
        current = await resolution_as_of(s, event_row, utcnow())
        assert current["status"] == "candidate"
        assert current["execution_confirmed"] is False
        assert current["learning_sale_label_eligible"] is False
        saved = await s.get(MarketplaceEvidence, event_row.id)
        assert saved.gift_id is None and saved.payload == original_payload
        # Actual historical feature extractor does not consume late events as quotes/labels.
        data = await analytics_data(s, "42", "TON", t0)
        assert not data.quotes
        assert await s.scalar(select(func.count()).select_from(SystemEvent)) == 1


async def test_verified_identity_is_separate_from_execution(evidence_storage):
    _, sessions, _ = evidence_storage
    t0, gift, event_row = await seed(sessions)
    t1 = utcnow() - timedelta(seconds=2)
    identity = IdentityEvidence(
        id=uuid4(),
        source="getgems",
        canonical_gift_id=gift.id,
        currency="TON",
        source_gift_id=event_row.source_asset_id,
        origin_id="synthetic-identity",
        identity_version="canonical-evidence-v1",
        status=CONFIRMED,
        identity_evidence={"source_snapshot_id": "synthetic"},
        observed_at=t1,
        ingested_at=t1,
    )
    async with sessions.begin() as s:
        s.add(identity)
        await s.flush()
        assert await append_resolution(s, event_row, gift, t1, evidence=identity)
    async with sessions() as s:
        old = await resolution_as_of(s, event_row, t0)
        assert old["status"] == "unresolved"
        new = await resolution_as_of(s, event_row, utcnow())
        assert new["status"] == "verified" and not new["execution_confirmed"]
        assert not new["learning_sale_label_eligible"]


async def test_missing_basis_and_future_reference_are_rejected(evidence_storage):
    _, sessions, _ = evidence_storage
    t0, gift, event_row = await seed(sessions)
    identity = IdentityEvidence(
        source="getgems",
        canonical_gift_id=gift.id,
        source_gift_id=event_row.source_asset_id,
        status=CONFIRMED,
        observed_at=utcnow() + timedelta(hours=1),
        ingested_at=utcnow() + timedelta(hours=1),
    )
    async with sessions.begin() as s:
        with pytest.raises(ValueError, match="verification_basis"):
            await append_resolution(s, event_row, gift, utcnow(), evidence=identity)
        event_row.payload = {**event_row.payload, "canonical_identity_conflict": True}
        with pytest.raises(ValueError, match="source_identity_conflict"):
            await append_resolution(s, event_row, gift, utcnow())
        # Restore detached object only; no source-row update is issued.


async def test_bounded_reconciliation_is_restart_idempotent(evidence_storage):
    _, sessions, _ = evidence_storage
    _, _, _ = await seed(sessions)
    async with sessions.begin() as s:
        assert await reconcile_late_candidates(s, utcnow(), limit=1) == 1
    async with sessions.begin() as s:
        assert await reconcile_late_candidates(s, utcnow(), limit=1) == 0
        with pytest.raises(ValueError, match="capacity"):
            await reconcile_late_candidates(s, utcnow(), limit=201)


async def test_targeted_read_api_exposes_old_resolution_without_future_leak(evidence_storage):
    _, sessions, cfg = evidence_storage
    t0, gift, source = await seed(sessions)
    async with sessions.begin() as s:
        await append_resolution(s, source, gift, utcnow())
    application = FastAPI()
    application.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    ) as client:
        params = {"source_event_id": str(source.id)}
        old = await client.get("/getgems/evidence", params={**params, "as_of": t0.isoformat()})
        assert old.status_code == 200
        assert old.json()["items"][0]["identity_knowledge"]["status"] == "unresolved"
        current = await client.get("/getgems/evidence", params=params)
        assert current.status_code == 200 and len(current.json()["items"]) == 1
        knowledge = current.json()["items"][0]["identity_knowledge"]
        assert knowledge["status"] == "candidate"
        assert knowledge["execution_confirmed"] is False
        assert current.json()["items"][0]["gift_id"] is None
