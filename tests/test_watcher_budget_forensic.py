# Fixtures are explicitly imported for isolated PostgreSQL tests.
# ruff: noqa: F811
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.adapters.base import SourceUnavailable
from app.domain import utcnow
from app.models import ValueInfoAttempt
from app.value_info.repository import hourly_budget_used, reserve_rpc
from tests.test_value_info_repository import storage, value_storage  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("budget", [20, 400])
async def test_rolling_boundary_restart_and_concurrent_last_slot(
    value_storage, monkeypatch, budget
):
    _, sessions, _, targets, run = value_storage
    at = utcnow()
    monkeypatch.setattr("app.value_info.repository.utcnow", lambda: at)
    async with sessions.begin() as session:
        for i in range(budget):
            stamp = at - timedelta(hours=1) if i == 0 else at - timedelta(seconds=30)
            session.add(
                ValueInfoAttempt(
                    gift_id=targets[0].gift_id,
                    run_id=run,
                    method="payments.getUniqueStarGift",
                    observed_at=stamp,
                    ingested_at=stamp,
                )
            )
    async with sessions() as session:
        assert await hourly_budget_used(session, at) == budget - 1  # Open rolling boundary.

    async def charge(target):
        try:
            async with sessions.begin() as session:
                await reserve_rpc(
                    session, target, run, "payments.getUniqueStarGiftValueInfo", budget
                )
            return "reserved"
        except SourceUnavailable:
            return "blocked"

    # Separate connections simulate restart/concurrent contenders; no provider calls.
    assert sorted(await asyncio.gather(*(charge(t) for t in targets))) == ["blocked", "reserved"]
    async with sessions() as session:
        assert await hourly_budget_used(session, at) == budget
        total = await session.scalar(select(func.count()).select_from(ValueInfoAttempt))
        assert total == budget + 1
    # Reservation survives a provider failure/disconnection because invocation is external.
    assert await charge(targets[0]) == "blocked"
