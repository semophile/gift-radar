"""SQL telemetry stays separate from eligibility, CPU work, and market labels."""

# ruff: noqa: F811
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import DBAPIError

from app.analytics.models import AnalyticsCapacityError, Dataset
from app.learning.models import LearningPolicy
from app.learning.worker import BootstrapMetrics, cycle
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401


@pytest.mark.integration
async def test_bootstrap_metrics_count_one_sql_load_reused_by_all_horizons(seeded, monkeypatch):
    _, sessions, cfg, _ = seeded
    calls = []

    async def read(_sessions, _cfg, collection, currency, at, start=None):
        if start is not None:
            calls.append((collection, currency, at, start))
        return Dataset()

    async def settle(*args):
        return Counter()

    monkeypatch.setattr("app.learning.worker.read_data", read)
    monkeypatch.setattr("app.learning.worker.settle", settle)
    result = await cycle(sessions, cfg, LearningPolicy())
    metrics = result["historical_bootstrap_metrics"]
    assert metrics["attempts"] == metrics["completed"] == len(calls) > 0
    assert metrics["attempts"] == len({(c, currency) for c, currency, _, _ in calls})
    assert len(result["scopes"]) == len(calls) * 3
    assert metrics["timed_out"] == metrics["errored"] == metrics["capacity_refused"] == 0
    assert all(r["quotes"] == r["attributes"] == r["scans"] == 0 for r in metrics["records"])
    assert metrics["p50_seconds"] <= metrics["p95_seconds"] <= metrics["max_seconds"]
    assert result["counters"].get("scope_error", 0) == 0


@pytest.mark.integration
@pytest.mark.parametrize("outcome", ["timed_out", "capacity_refused"])
async def test_bootstrap_sql_failure_is_not_a_negative_label(seeded, monkeypatch, outcome):
    _, sessions, cfg, _ = seeded

    class CancelledQuery(Exception):
        sqlstate = "57014"

    async def read(_sessions, _cfg, collection, currency, at, start=None):
        if start is not None:
            if outcome == "timed_out":
                raise DBAPIError(None, None, CancelledQuery(), False)
            raise AnalyticsCapacityError("analytics_capacity_exceeded")
        return Dataset()

    async def settle(*args):
        return Counter()

    monkeypatch.setattr("app.learning.worker.read_data", read)
    monkeypatch.setattr("app.learning.worker.settle", settle)
    result = await cycle(sessions, cfg, LearningPolicy())
    metrics = result["historical_bootstrap_metrics"]
    assert metrics["attempts"] > 0 and metrics[outcome] == metrics["attempts"]
    assert metrics["completed"] == metrics["errored"] == 0
    if outcome == "timed_out":
        assert result["counters"]["scope_error"] == metrics["attempts"]
        assert all(
            s["status"] == "LEARNING_SCOPE_ERROR"
            and s["sqlstate"] == "57014"
            and s["horizon_seconds"] == 3600
            for s in result["scopes"]
        )
        assert not any(key.startswith("models_") for key in result["counters"])
    else:
        assert result["counters"].get("scope_error", 0) == 0
        assert result["counters"]["bootstrap_capacity_refused"] == metrics["attempts"]
        assert all(s["status"] == "INSUFFICIENT_HISTORY" for s in result["scopes"])


async def test_bootstrap_metrics_bound_records_and_never_swallow_other_errors(monkeypatch):
    async def failed(*args):
        raise ValueError("private-body-must-not-be-serialized")

    monkeypatch.setattr("app.learning.worker.read_data", failed)
    metrics = BootstrapMetrics()
    metrics.limit = 2
    at = datetime(2026, 1, 1, tzinfo=UTC)
    for _ in range(3):
        with pytest.raises(ValueError):
            await metrics.read(None, None, "42", "TON", at, at - timedelta(days=2), 3600)
    payload = metrics.payload()
    assert payload["attempts"] == payload["errored"] == 3
    assert len(payload["records"]) == 2 and payload["records_omitted"] == 1
    assert "private-body" not in str(payload)
