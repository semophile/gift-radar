# Imported integration fixtures are injected intentionally.
# ruff: noqa: F811
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.models import PaperTrade
from app.repository import persist_simulation, simulation_results
from app.simulation.backtest import run_backtest
from app.simulation.models import Strategy
from tests.test_analytics_repository import analytics_storage  # noqa: F401
from tests.test_simulation import paper_data  # noqa: F401
from tests.test_simulation_repository import (
    AT,
    RECORDED,
    fingerprint,
    paper_storage,  # noqa: F401
)

pytestmark = pytest.mark.integration


async def test_postgres_strict_mode_persists_once_without_source_history_mutation(paper_storage):
    _, sessions, _, data = paper_storage
    before = await fingerprint(sessions)
    result = run_backtest(
        data,
        "42",
        "TON",
        AT,
        AT + timedelta(seconds=600),
        Strategy(fill_mode="CONFIRMED_EVIDENCE_ONLY", step_seconds=60),
    )
    assert not result.trades and not result.real_execution
    assert result.pnl_classification == "MARK_TO_MODEL"
    async with sessions.begin() as session:
        first = await persist_simulation(session, result, RECORDED)
    async with sessions.begin() as session:
        repeated = await persist_simulation(session, result, RECORDED + timedelta(seconds=1))
    assert first == repeated
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(PaperTrade)) == 0
        assert not await simulation_results(session, RECORDED - timedelta(microseconds=1))
        stored = await simulation_results(session, RECORDED)
        assert len(stored) == 1
        assert stored[0].result.strategy.fill_mode == "confirmed-evidence-only"
    assert await fingerprint(sessions) == before
