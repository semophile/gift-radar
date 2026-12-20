"""Real PostgreSQL checks for coverage clocks and isolated public Fragment research."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text

from app.domain import utcnow
from app.fragment import OBSERVATION, observe_once, router
from app.models import Gift, GiftAlias, ListingSnapshot, SystemEvent
from app.sales.api import stored_research
from app.value_info.coverage import coverage
from tests.test_sales import AT
from tests.test_sales_repository import sales_storage as sales_storage

pytestmark = pytest.mark.integration


async def test_coverage_counts_unique_gifts_and_excludes_late_polls(sales_storage):
    _, sessions, _ = sales_storage
    async with sessions.begin() as session:
        gift = await session.scalar(select(Gift))
        session.add(GiftAlias(source="telegram", source_gift_id="123", gift_id=gift.id))
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        early = await coverage(session, AT, detailed=True)
        late = await coverage(session, AT + timedelta(minutes=10), detailed=True)
    assert early["known_verified_gifts"] == 1
    assert early["observed_unique_gifts"] == 0
    assert late["observed_unique_gifts"] == 1 and late["coverage_fraction"] == 1
    assert late["eligible_value_polls"] == 2 and late["repeat_value_polls"] == 1
    assert late["collections"][0]["observed_gifts"] == 1
    assert late["attributes"][0]["known_gifts"] == 1
    assert late["market_complete"] is False
    assert "private-digest" not in str(late)


def public_observation(now):
    payload = {
        "observed_at": now.isoformat(),
        "status": "PUBLIC_OBSERVATIONS_UNVERIFIED_IDENTITY",
        "historical_claims": [
            {
                "source_subject": "/gift/synthetic-1",
                "event_at": (now - timedelta(days=2)).isoformat(),
                "reported_sale_price": "10",
                "currency": "TON",
            }
        ],
        "source_quote_proxies": [
            {"source_subject": "/gift/synthetic-2", "reported_ask_proxy": "4", "currency": "TON"}
        ],
    }
    return SimpleNamespace(observed_at=now, status=payload["status"], safe_dict=lambda: payload)


async def test_fragment_restart_due_and_read_only_event_dedup(sales_storage):
    engine, sessions, cfg = sales_storage
    cfg = cfg.model_copy(update={"collectors_enabled": True})
    at = utcnow()
    before = None
    async with sessions() as session:
        before = await session.scalar(select(func.count()).select_from(ListingSnapshot))
    probe = SimpleNamespace(observe=AsyncMock(return_value=public_observation(at)))
    assert await observe_once(probe, sessions, engine, cfg) == probe.observe.return_value.status
    restarted = SimpleNamespace(observe=AsyncMock())
    assert await observe_once(restarted, sessions, engine, cfg) == "not_due"
    restarted.observe.assert_not_awaited()
    async with sessions.begin() as session:
        # Another snapshot of the same old sale must not produce a new sale count.
        session.add(
            SystemEvent(
                kind=OBSERVATION,
                source="fragment",
                observed_at=at,
                ingested_at=at,
                details=public_observation(at).safe_dict(),
            )
        )
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        old = (await client.get("/fragment/status", params={"as_of": AT.isoformat()})).json()
        assert old["reported_historical_claims"] == 0
        actual = (await client.get("/fragment/observations")).json()
        assert actual["reported_historical_claims"] == 1
        assert actual["verified_mappings"] == 0 and not actual["learning_labels_enabled"]
        assert actual["source_quote_proxies"] == 1
        assert (await client.post("/fragment/status")).status_code == 405
        assert (
            await client.get("/fragment/status", params={"as_of": "2099-01-01T00:00:00Z"})
        ).status_code == 422
    async with sessions() as session:
        assert before == await session.scalar(select(func.count()).select_from(ListingSnapshot))
        model_status = await stored_research(session, at, cfg)
        assert model_status["model_status"] == "INSUFFICIENT_HISTORY"
        assert not model_status["training_triggered_by_get"]
