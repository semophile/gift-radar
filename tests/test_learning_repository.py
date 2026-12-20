# Imported pytest fixtures are intentionally injected as test parameters.
# ruff: noqa: F811
from datetime import datetime, timedelta
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.learning.api import router
from app.learning.prediction import evaluate, forecast
from app.models import LearningArtifact, ListingSnapshot
from app.repository import (
    analytics_data,
    learning_artifacts,
    pending_learning_forecasts,
    persist_learning,
    recorded_learning_examples,
)
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401
from tests.test_learning import (  # noqa: F401
    AT,
    learning_data,
    learning_policy,
    learning_rows,
    trained,
)

pytestmark = pytest.mark.integration


async def test_sales_research_ownership_does_not_block_learning_writes_or_pin_transaction(
    seeded, monkeypatch
):
    import asyncio

    from app.learning.worker import worker_event
    from app.sales.worker import WORKER_LOCK, run_worker

    engine, sessions, cfg, _ = seeded
    reached = asyncio.Event()

    async def parked_cycle(*args):
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("app.sales.worker.cycle", parked_cycle)
    task = asyncio.create_task(run_worker(engine, sessions, cfg))
    try:
        await asyncio.wait_for(reached.wait(), 10)
        # An active sales audit must not block an unrelated append-only learning write.
        await asyncio.wait_for(worker_event(sessions, AT, "waiting", {}), 3)
        async with sessions() as session:
            owner = (
                await session.execute(
                    text(
                        "SELECT a.xact_start, a.state FROM pg_stat_activity a "
                        "JOIN pg_locks l ON l.pid=a.pid "
                        "WHERE l.locktype='advisory' AND l.objid=:key AND l.granted "
                        "AND a.datname=current_database()"
                    ),
                    {"key": WORKER_LOCK},
                )
            ).one()
            assert owner.xact_start is None
            assert owner.state == "idle"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_worker_session_lock_does_not_pin_database_transaction(seeded, monkeypatch):
    import asyncio

    from app.learning.worker import WORKER_LOCK, run_worker

    engine, sessions, cfg, _ = seeded
    reached = asyncio.Event()

    async def parked_cycle(*args):
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("app.learning.worker.cycle", parked_cycle)
    task = asyncio.create_task(run_worker(engine, sessions, cfg))
    try:
        await asyncio.wait_for(reached.wait(), 10)
        async with sessions() as s:
            state = (
                await s.execute(
                    text(
                        "SELECT a.xact_start, a.state FROM pg_stat_activity a "
                        "JOIN pg_locks l ON l.pid=a.pid "
                        "WHERE l.locktype='advisory' AND l.objid=:key "
                        "AND a.datname=current_database()"
                    ),
                    {"key": WORKER_LOCK},
                )
            ).one()
            assert state.xact_start is None
            assert state.state == "idle"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_oversized_bootstrap_does_not_starve_recorded_model_or_other_scopes(
    seeded, learning_policy, monkeypatch
):
    from app.analytics.models import AnalyticsCapacityError, Dataset
    from app.learning.worker import cycle

    _, sessions, cfg, _ = seeded

    async def bounded_read(_sessions, _cfg, collection, currency, at, start=None):
        if start is not None:
            raise AnalyticsCapacityError("analytics_capacity_exceeded")
        return Dataset()

    monkeypatch.setattr("app.learning.worker.read_data", bounded_read)
    result = await cycle(sessions, cfg, learning_policy)
    assert result["counters"]["bootstrap_capacity_refused"] > 0
    assert result["counters"].get("scope_error", 0) == 0
    assert all(r["status"] == "INSUFFICIENT_HISTORY" for r in result["scopes"])
    async with sessions() as s:
        models = (
            await s.scalars(
                select(LearningArtifact.payload).where(LearningArtifact.kind == "model")
            )
        ).all()
        assert models
        assert all(r["diagnostics"]["historical_bootstrap_capacity_refused"] == 1 for r in models)


async def test_slow_settlement_does_not_backdate_current_frames_or_move_training_cutoff(
    seeded, learning_policy, monkeypatch
):
    from collections import Counter

    from app.analytics.models import Dataset
    from app.domain import utcnow
    from app.learning.worker import cycle

    _, sessions, cfg, _ = seeded
    now = utcnow()
    cutoff = now - timedelta(hours=2)
    clock = [cutoff]
    reads = []

    async def slow_settle(*args):
        clock[0] = now
        return Counter()

    async def observed_read(_sessions, _cfg, collection, currency, at, start=None):
        reads.append((at, start))
        return Dataset()

    def ticking_clock():
        clock[0] += timedelta(microseconds=1)
        return clock[0]

    monkeypatch.setattr("app.learning.worker.utcnow", ticking_clock)
    monkeypatch.setattr("app.learning.worker.settle", slow_settle)
    monkeypatch.setattr("app.learning.worker.read_data", observed_read)
    result = await cycle(sessions, cfg, learning_policy)
    assert result["counters"].get("scope_error", 0) == 0
    assert reads and all(at >= now for at, start in reads if start is None)
    async with sessions() as s:
        reports = (
            await s.scalars(
                select(LearningArtifact.payload).where(LearningArtifact.kind == "model")
            )
        ).all()
        assert reports and all(
            datetime.fromisoformat(r["as_of"]) == cutoff + timedelta(microseconds=1)
            for r in reports
        )


async def test_training_status_retains_dated_completed_counts_without_future_leak(seeded):
    from app.domain import utcnow

    _, sessions, _, _ = seeded
    at = utcnow() - timedelta(minutes=2)
    async with sessions.begin() as s:
        before = await s.scalar(select(func.count()).select_from(ListingSnapshot))
        for number, seconds, state, scopes in [
            (991, 0, "waiting", [{"status": "EXPERIMENTAL"}, {"status": "INSUFFICIENT_HISTORY"}]),
            (992, 30, "training", []),
            (993, 60, "waiting", [{"status": "SHADOW_VALIDATED"}]),
        ]:
            clock = at + timedelta(seconds=seconds)
            await persist_learning(
                s,
                "worker",
                {
                    "id": str(UUID(int=number)),
                    "as_of": clock.isoformat(),
                    "state": state,
                    "scopes": scopes,
                },
                clock,
            )
    app = FastAPI()
    app.include_router(router(sessions))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        response = await c.get(
            "/learning/status", params={"as_of": (at + timedelta(seconds=40)).isoformat()}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["state"] == "training"
        assert data["last_completed"]["trained"] == 1
        assert data["last_completed"]["validated"] == 0
        assert data["last_completed"]["recorded_at"] == at.isoformat()
        assert (
            data["last_completed"]["basis"] == "last_completed_cycle_not_current_training_progress"
        )
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == before


async def test_postgres_append_only_idempotency_and_both_clocks(seeded, trained):
    _, sessions, _, _ = seeded
    before = None
    recorded = trained.as_of + timedelta(seconds=1)
    async with sessions() as s:
        before = await s.scalar(select(func.count()).select_from(ListingSnapshot))
    async with sessions.begin() as s:
        assert (
            await persist_learning(s, "model", trained.model_dump(mode="json"), recorded)
            == recorded
        )
        assert (
            await persist_learning(s, "model", trained.model_dump(mode="json"), recorded)
            == recorded
        )
    async with sessions() as s:
        assert not await learning_artifacts(s, "model", trained.as_of)
        assert len(await learning_artifacts(s, "model", recorded)) == 1
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == before
        assert await s.scalar(select(func.count()).select_from(LearningArtifact)) == 1
    with pytest.raises(ValueError, match="identity_conflict"):
        async with sessions.begin() as s:
            await persist_learning(
                s, "model", trained.model_copy(update={"rows": 1}).model_dump(mode="json"), recorded
            )
    for statement in (
        "UPDATE learning_artifacts SET kind='worker'",
        "DELETE FROM learning_artifacts",
    ):
        with pytest.raises(DBAPIError):
            async with sessions.begin() as s:
                await s.execute(text(statement))


async def test_forecast_evaluation_restart_dedup_and_read_api(
    seeded, learning_rows, learning_policy
):
    _, sessions, _, _ = seeded
    frame = learning_rows[0].frame
    value = forecast(frame, 300, 1, learning_policy)
    created = frame.as_of + timedelta(seconds=1)
    async with sessions.begin() as s:
        await persist_learning(s, "forecast", value.model_dump(mode="json"), created)
    async with sessions() as s:
        assert not await pending_learning_forecasts(s, created)
        assert len(await pending_learning_forecasts(s, value.target_at)) == 1
    evaluation = evaluate(value, None, value.target_at)
    async with sessions.begin() as s:
        await persist_learning(s, "evaluation", evaluation.model_dump(mode="json"), value.target_at)
    async with sessions() as s:
        assert not await pending_learning_forecasts(s, value.target_at)
    app = FastAPI()
    app.include_router(router(sessions))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for endpoint in ("forecasts", "evaluations", "models", "status", "dashboard", "metrics"):
            result = await client.get("/learning/" + endpoint)
            assert result.status_code == 200
        response = await client.get(
            "/learning/forecasts", params={"as_of": frame.as_of.isoformat()}
        )
        assert response.json()["items"] == []
        assert (await client.post("/learning/forecasts")).status_code == 405
        assert (await client.post("/learning/metrics")).status_code == 405
        assert (await client.get("/learning/models/" + str(UUID(int=1)))).status_code == 404
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(LearningArtifact)) == 2


async def test_api_does_not_expose_model_blob_or_backfill_future(seeded, trained):
    _, sessions, _, _ = seeded
    recorded = trained.as_of + timedelta(seconds=1)
    async with sessions.begin() as s:
        await persist_learning(s, "model", trained.model_dump(mode="json"), recorded)
    app = FastAPI()
    app.include_router(router(sessions))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        visible = (await c.get("/learning/models/" + trained.id)).json()
        assert "model_json" not in visible["result"]
        assert visible["result"]["model_sha256"] == trained.model_sha256
        assert (
            await c.get(
                "/learning/models/" + trained.id, params={"as_of": trained.as_of.isoformat()}
            )
        ).status_code == 404


async def test_model_and_forecast_recording_before_asof_forbidden(seeded, trained):
    _, sessions, _, _ = seeded
    with pytest.raises(ValueError, match="recording"):
        async with sessions.begin() as s:
            await persist_learning(s, "model", trained.model_dump(mode="json"), AT)


async def test_live_training_pairs_use_frozen_features_and_actual_label_availability(
    seeded, learning_rows, learning_policy
):
    _, sessions, _, _ = seeded
    frame = learning_rows[0].frame
    value = forecast(frame, 300, 1, learning_policy)
    follow = frame.model_copy(
        update={
            "as_of": value.target_at,
            "latest_observed_at": value.target_at,
            "run_ids": ("new-independent-run",),
            "median": frame.median * 2,
        }
    )
    result = evaluate(value, follow, value.target_at)
    delayed = value.target_at + timedelta(hours=1)
    async with sessions.begin() as s:
        await persist_learning(s, "forecast", value.model_dump(mode="json"), frame.as_of)
        await persist_learning(s, "evaluation", result.model_dump(mode="json"), delayed)
    async with sessions() as s:
        assert not await recorded_learning_examples(
            s, "42", "TON", 300, delayed - timedelta(seconds=1), AT, 100
        )
        pairs = await recorded_learning_examples(s, "42", "TON", 300, delayed, AT, 100)
        assert len(pairs) == 1 and pairs[0].origin == "recorded_forecast"
        assert pairs[0].label_available_at == delayed
        assert pairs[0].frame == frame and pairs[0].label == follow.median
        assert (
            len(
                await recorded_learning_examples(
                    s,
                    "42",
                    "TON",
                    300,
                    delayed,
                    AT,
                    100,
                    version=value.version,
                    feature_count=len(frame.features),
                )
            )
            == 1
        )
        assert not await recorded_learning_examples(
            s, "42", "TON", 300, delayed, AT, 100, version="old-incompatible-version"
        )
        assert not await recorded_learning_examples(
            s, "42", "TON", 300, delayed, AT, 100, feature_count=len(frame.features) - 2
        )
        assert not await recorded_learning_examples(s, "42", "XTR", 300, delayed, AT, 100)
        assert not await recorded_learning_examples(s, "42", "TON", 600, delayed, AT, 100)
        from app.analytics.models import AnalyticsCapacityError

        with pytest.raises(AnalyticsCapacityError, match="capacity"):
            await recorded_learning_examples(s, "42", "TON", 300, delayed, AT, 0)
    app = FastAPI()
    app.include_router(router(sessions))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        hidden = await client.get("/learning/metrics", params={"as_of": result.as_of.isoformat()})
        assert hidden.json()["items"] == []
        metrics = (await client.get("/learning/metrics")).json()
        assert metrics["realized_profit"] is None and metrics["sales_prediction_quality"] is None
        assert metrics["items"][0]["available_forecasts"] == 1
        assert metrics["items"][0]["time_buckets_with_labels"] == 1
        assert metrics["items"][0]["mae_log_macro"] == result.absolute_log_error


async def test_compact_attribute_reader_preserves_asof_history(seeded):
    from app.analytics.engine import View

    _, sessions, _, data = seeded
    end = max(max(q.observed_at, q.ingested_at) for q in data.quotes)
    start = min(q.observed_at for q in data.quotes)
    for lower in (None, start):
        async with sessions.begin() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            original = await analytics_data(s, "42", "TON", end, lower)
            compact = await analytics_data(s, "42", "TON", end, lower, compact_attributes=True)
        assert compact.quotes == original.quotes and compact.scans == original.scans
        assert len(compact.attributes) <= len(original.attributes)
        times = sorted({q.observed_at for q in original.quotes} | {end})
        for at in times:
            left, right = View(original, "42", "TON", at), View(compact, "42", "TON", at)
            assert left.attrs == right.attrs and left.quotes == right.quotes


async def test_dense_attribute_history_compaction_keeps_latest_without_join_explosion(seeded):
    from app.models import GiftAttribute

    _, sessions, cfg, data = seeded
    quote = data.quotes[-1]
    at = max(max(q.observed_at, q.ingested_at) for q in data.quotes)
    async with sessions.begin() as s:
        for i in range(1000):
            clock = min(q.observed_at for q in data.quotes) - timedelta(minutes=i + 1)
            s.add(
                GiftAttribute(
                    gift_id=quote.gift_id,
                    source=quote.source,
                    kind="model",
                    source_id="historical-model",
                    name=f"Older model {i}",
                    observed_at=clock,
                    ingested_at=clock,
                )
            )
    async with sessions.begin() as s:
        await s.execute(text("SET TRANSACTION READ ONLY"))
        await s.execute(text("SET LOCAL statement_timeout = '15000'"))
        compact = await analytics_data(s, "42", "TON", at, compact_attributes=True)
        full = await analytics_data(s, "42", "TON", at)
    from app.analytics.engine import View

    assert View(compact, "42", "TON", at).attrs == View(full, "42", "TON", at).attrs
    assert len(compact.attributes) < len(full.attributes)
    assert compact.quotes == full.quotes
    from app.analytics.api import router as analytics_router

    app = FastAPI()
    app.include_router(
        analytics_router(sessions, cfg.model_copy(update={"analytics_max_rows": 100}))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for endpoint in ("current", "compare"):
            response = await c.get(
                "/analytics/" + endpoint,
                params={"collection_id": "42", "currency": "TON", "as_of": at.isoformat()},
            )
            assert response.status_code == 200


async def test_learning_scope_failure_does_not_stop_other_scope_or_mutate_source_history(
    seeded, learning_policy, monkeypatch
):
    from app.analytics.models import Dataset
    from app.learning.worker import cycle

    _, sessions, cfg, _ = seeded

    async def isolated_read(_sessions, _cfg, _collection, currency, _at, start=None):
        if currency == "TON":
            raise RuntimeError("synthetic_sensitive_exception_body_must_not_be_logged")
        return Dataset()

    monkeypatch.setattr("app.learning.worker.read_data", isolated_read)
    statement = text(
        "SELECT md5(coalesce(string_agg(row_to_json(t)::text, '' ORDER BY id), '')) "
        "FROM listing_snapshots t"
    )
    async with sessions() as s:
        before = await s.scalar(statement)
    result = await cycle(sessions, cfg, learning_policy)
    assert result["counters"]["scope_error"] == 1
    assert result["counters"]["models_INSUFFICIENT_HISTORY"] == 1
    assert {r["currency"] for r in result["scopes"]} == {"TON", "XTR"}
    assert (
        next(r for r in result["scopes"] if r["currency"] == "TON")["error_code"] == "RuntimeError"
    )
    async with sessions() as s:
        assert await s.scalar(statement) == before
        payloads = (await s.scalars(select(LearningArtifact.payload))).all()
        assert "synthetic_sensitive_exception_body" not in str(payloads)


async def test_pending_id_hash_ignores_null_parents_and_keeps_clocks_and_order(seeded):
    _, sessions, _, _ = seeded
    ids = [UUID(int=9100 + i) for i in range(6)]
    async with sessions.begin() as s:
        s.add_all(
            [
                LearningArtifact(
                    id=ids[i],
                    kind="forecast",
                    as_of=AT,
                    recorded_at=(AT + timedelta(hours=2) if i == 3 else AT),
                    target_at=AT + timedelta(minutes=i),
                    payload={"marker": i},
                )
                for i in range(4)
            ]
        )
        await s.flush()
        s.add_all(
            [
                LearningArtifact(
                    id=ids[4],
                    kind="evaluation",
                    parent_id=ids[0],
                    as_of=AT,
                    recorded_at=AT,
                    payload={},
                ),
                LearningArtifact(
                    id=ids[5],
                    kind="evaluation",
                    parent_id=None,
                    as_of=AT,
                    recorded_at=AT,
                    payload={},
                ),
            ]
        )
    async with sessions.begin() as s:
        before = await s.scalar(select(func.count()).select_from(LearningArtifact))
        assert await pending_learning_forecasts(s, AT + timedelta(minutes=10)) == [
            {"marker": 1},
            {"marker": 2},
        ]
        assert await pending_learning_forecasts(s, AT + timedelta(minutes=10), 1) == [
            {"marker": 1},
        ]
        assert await s.scalar(select(func.count()).select_from(LearningArtifact)) == before
