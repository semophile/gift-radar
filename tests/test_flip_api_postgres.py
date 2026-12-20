"""Read-only assessment serialization keeps Decimal price precision."""

# ruff: noqa: F811
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.flip.api import router
from app.flip.storage import FlipArtifact
from tests.test_analytics import AT, target
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401

pytestmark = pytest.mark.integration


async def test_assessment_decimal_prices_and_zero_persistence(seeded):
    _, sessions, _, data = seeded
    api = FastAPI()
    api.include_router(router(sessions))
    q = target(data)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://test"
    ) as c:
        response = await c.get(f"/flip/evaluate/{q.listing_id}", params={"as_of": AT.isoformat()})
        assert response.status_code == 200
        result = response.json()
        assert isinstance(result["ask"], str) and Decimal(result["ask"]) == q.price
        assert result["future_outcome"] is None and not result["trading_enabled"]
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(FlipArtifact)) == 0
