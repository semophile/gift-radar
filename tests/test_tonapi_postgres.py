"""Native PostgreSQL: shadow receipts share append-only evidence, never sale labels."""

# ruff: noqa: F811
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.adapters.tonapi import TonapiClient
from app.domain import utcnow
from app.getgems import history_fact
from app.models import LearningArtifact, MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import persist_market_evidence
from app.tonapi import cycle, router
from tests.test_getgems_postgres import event, evidence_storage  # noqa: F401

pytestmark = pytest.mark.integration


async def test_missing_config_zero_calls_other_evidence_unchanged(evidence_storage):
    _, sessions, cfg = evidence_storage
    client = TonapiClient(cfg)
    try:
        state = await cycle(sessions, cfg, client)
        assert state["status"] == "TONAPI_NOT_CONFIGURED" and not client.metrics
        assert state["learning_labels_created"] == 0
        async with sessions() as session:
            assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 0
            assert await session.scalar(select(func.count()).select_from(LearningArtifact)) == 0
    finally:
        await client.close()


async def test_cursor_replay_is_append_only_no_sale_labels_and_asof(evidence_storage):
    engine, sessions, cfg = evidence_storage
    at = utcnow() - timedelta(minutes=5)
    raw = event(at)
    raw["isOffchain"] = True
    async with sessions.begin() as session:
        await persist_market_evidence(session, [history_fact(raw, at, "/v1/nfts/history/gifts")])
    cfg = cfg.model_copy(update={"tonapi_enabled": True, "tonapi_api_key": SecretStr("synthetic")})
    client = TonapiClient(
        cfg, httpx.MockTransport(lambda r: pytest.fail("Offchain must not call TONAPI"))
    )
    try:
        first = await cycle(sessions, cfg, client)
        second = await cycle(sessions, cfg, client)
        assert first["checked_candidates"] == second["checked_candidates"] == 1
        async with sessions() as session:
            assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 2
            assert await session.scalar(select(func.count()).select_from(LearningArtifact)) == 0
            saved = await session.get(MarketplaceCheckpoint, ("tonapi", "worker"))
            assert saved.state["cursor"]
        with pytest.raises(DBAPIError):
            async with engine.begin() as connection:
                await connection.execute(
                    text("UPDATE marketplace_evidence SET payload='{}' WHERE source='tonapi'")
                )
        api = FastAPI()
        api.include_router(router(sessions, cfg))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as c:
            old = await c.get("/tonapi/evidence", params={"as_of": at.isoformat()})
            assert old.json()["items"] == []
            now = await c.get("/tonapi/evidence")
            assert len(now.json()["items"]) == 1
            assert now.json()["items"][0]["result"]["learning_sale_label_eligible"] is False
            assert (await c.get("/tonapi/status")).json()["mode"] == "shadow"
            assert (await c.post("/tonapi/evidence")).status_code == 405
    finally:
        await client.close()


@pytest.mark.parametrize("budget", [1, 3600])
async def test_durable_budget_includes_failed_attempts_and_survives_client_restart(
    evidence_storage, monkeypatch, budget
):
    _, sessions, cfg = evidence_storage
    # Reserve via a real eligible identity row, using the existing canonical reconciler table.
    from uuid import uuid4

    from app.identity.models import IdentityEvidence
    from app.models import CollectionRow, Gift
    from tests.test_tonapi import COLLECTION, NFT

    at = utcnow() - timedelta(minutes=1)
    gift_id = uuid4()
    async with sessions.begin() as s:
        s.add(CollectionRow(id="42", name="Synthetic"))
        await s.flush()
        s.add(
            Gift(
                id=gift_id,
                canonical_key="synthetic-tonapi",
                collection_id="42",
                number=1,
                collection_verified=True,
            )
        )
        await s.flush()
        s.add(
            IdentityEvidence(
                canonical_gift_id=gift_id,
                source="getgems",
                source_gift_id=NFT,
                origin_id="synthetic",
                identity_version="synthetic",
                status="CANONICAL_CONFIRMED",
                identity_evidence={},
                observed_at=at,
                ingested_at=at,
            )
        )
        fact = history_fact(
            {**event(at), "address": NFT, "collectionAddress": COLLECTION},
            at,
            "/v1/nfts/history/gifts",
        )
        fact.update(gift_id=gift_id, collection_id="42")
        await persist_market_evidence(s, [fact])
    cfg = cfg.model_copy(
        update={
            "tonapi_enabled": True,
            "tonapi_api_key": SecretStr("synthetic"),
            "tonapi_hourly_request_budget": budget,
        }
    )
    calls = []

    if budget > 1:
        async with sessions.begin() as s:
            s.add(
                MarketplaceCheckpoint(
                    source="tonapi",
                    scope="rate",
                    observed_at=utcnow(),
                    state={"reservations": [utcnow().timestamp()] * (budget - 1)},
                )
            )

    def failure(request):
        calls.append(request)
        raise httpx.ReadTimeout("synthetic secret", request=request)

    async def no_wait(_):
        pass

    monkeypatch.setattr("app.adapters.tonapi.asyncio.sleep", no_wait)
    for _ in range(2):
        client = TonapiClient(cfg, httpx.MockTransport(failure))
        try:
            state = await cycle(sessions, cfg, client)
            assert state["status"] == "TONAPI_BUDGET_EXHAUSTED"
        finally:
            await client.close()
    assert len(calls) == 1
    async with sessions() as s:
        rate = await s.get(MarketplaceCheckpoint, ("tonapi", "rate"))
        assert len(rate.state["reservations"]) == budget
        assert await s.scalar(select(func.count()).select_from(LearningArtifact)) == 0


async def test_unresolved_candidate_has_due_marker_and_can_be_reconsidered(evidence_storage):
    _, sessions, cfg = evidence_storage
    from app.tonapi import select_candidates
    from tests.test_tonapi import COLLECTION, NFT

    at = utcnow() - timedelta(minutes=1)
    raw = {**event(at), "address": NFT, "collectionAddress": COLLECTION}
    async with sessions.begin() as s:
        await persist_market_evidence(s, [history_fact(raw, at, "/v1/nfts/history/gifts")])
    cfg = cfg.model_copy(update={"tonapi_enabled": True, "tonapi_api_key": SecretStr("synthetic")})
    client = TonapiClient(
        cfg, httpx.MockTransport(lambda r: pytest.fail("Unverified identity must not be queried"))
    )
    try:
        first = await cycle(sessions, cfg, client)
        assert first["checked_candidates"] == 1 and not client.metrics
        async with sessions() as s:
            assert not await select_candidates(s, cfg, utcnow())
            assert len(await select_candidates(s, cfg, utcnow() + timedelta(hours=2))) == 1
        assert (await cycle(sessions, cfg, client))["checked_candidates"] == 1
    finally:
        await client.close()
