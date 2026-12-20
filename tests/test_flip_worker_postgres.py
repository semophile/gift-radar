"""Prospective worker restart, censored outcomes and zero history mutation."""

# ruff: noqa: F811
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.domain import utcnow
from app.flip.models import FlipPolicy
from app.flip.repository import append_artifact
from app.flip.storage import FlipArtifact
from app.flip.worker import cycle, outcomes
from app.models import ListingSnapshot
from tests.test_analytics import AT, target
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401

pytestmark = pytest.mark.integration


async def test_worker_freezes_every_considered_candidate_and_resumes(seeded, monkeypatch):
    from app.flip import repository, worker

    monkeypatch.setattr(worker, "utcnow", lambda: AT)
    monkeypatch.setattr(repository, "utcnow", lambda: AT)
    _, sessions, cfg, _ = seeded
    policy = FlipPolicy(max_candidates=2)
    first = await cycle(sessions, cfg, policy)
    assert first["discovered"] == first["decisions_saved"] == 2 and first["errors"] == 0
    assert first["paper_entries"] == 0 and not first["trading_enabled"]
    assert first["funnel"]["DISCOVERED"] == 2
    assert first["funnel"].get("REJECTED", 0) + first["funnel"].get("WATCH_ELIGIBLE", 0) == 2
    assert await cycle(sessions, cfg, policy) == first
    async with sessions() as s:
        assert (
            await s.scalar(
                select(func.count())
                .select_from(FlipArtifact)
                .where(FlipArtifact.kind == "decision")
            )
            == 2
        )


async def test_mature_unknown_outcome_not_a_sale_or_negative_label(seeded):
    _, sessions, _, data = seeded
    q = target(data)
    key = uuid4()
    at = utcnow() - timedelta(days=2)
    frozen = {"listing_id": q.listing_id, "ask": "10", "future_outcome": None}
    async with sessions.begin() as s:
        before = await s.scalar(select(func.count()).select_from(ListingSnapshot))
        await append_artifact(
            s, key=key, kind="decision", gift_id=q.gift_id, payload=frozen, observed_at=at
        )
    assert await outcomes(sessions, utcnow(), FlipPolicy()) == 1
    assert await outcomes(sessions, utcnow(), FlipPolicy()) == 0
    async with sessions() as s:
        assert (await s.get(FlipArtifact, key)).payload == frozen
        row = await s.scalar(select(FlipArtifact).where(FlipArtifact.kind == "outcome"))
        assert row.payload["status"] == "CENSORED_UNKNOWN" and row.payload["sale"] is None
        assert row.payload["realized_pnl"] is None and row.parent_id == key
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == before


async def test_input_diagnostics_are_safe_append_only_operational_facts(seeded, monkeypatch):
    from sqlalchemy.exc import DBAPIError

    from app.flip import repository, worker

    monkeypatch.setattr(worker, "utcnow", lambda: AT)
    monkeypatch.setattr(repository, "utcnow", lambda: AT)

    _, sessions, cfg, _ = seeded

    class DriverTimeout(Exception):
        sqlstate = "57014"

    async def unavailable(*args, **kwargs):
        raise DBAPIError("private SQL", {"token": "secret"}, DriverTimeout("private body"))

    monkeypatch.setattr(worker, "context", unavailable)
    async with sessions() as s:
        before = await s.scalar(select(func.count()).select_from(ListingSnapshot))
    summary = await cycle(sessions, cfg, FlipPolicy(max_candidates=1))
    assert summary["errors"] == summary["decisions_saved"] == 1
    assert summary["input_error_codes"] == {"DB_STATEMENT_TIMEOUT": 1}
    assert summary["input_error_stages"] == {"collection_context": 1}
    async with sessions() as s:
        row = await s.scalar(select(FlipArtifact).where(FlipArtifact.kind == "decision"))
        assert row.payload["opportunity"]["reasons"] == ["INPUT_UNAVAILABLE"]
        diagnostic = row.payload["input_diagnostic"]
        assert diagnostic["code"] == "DB_STATEMENT_TIMEOUT"
        assert diagnostic["stage"] == "collection_context"
        assert diagnostic["elapsed_ms"] >= 0
        assert "private" not in str(row.payload) and "secret" not in str(row.payload)
        assert not row.payload["paper_entry_created"]
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == before


async def test_outcome_requires_decision_knowledge_and_null_parent_is_not_a_match(seeded):
    _, sessions, _, data = seeded
    q = target(data)
    cutoff = utcnow() - timedelta(hours=1)
    observed = cutoff - timedelta(days=2)
    key = uuid4()
    async with sessions.begin() as s:
        await append_artifact(
            s,
            key=key,
            kind="decision",
            gift_id=q.gift_id,
            payload={"listing_id": q.listing_id, "ask": "10"},
            observed_at=observed,
        )
        await append_artifact(
            s,
            key=uuid4(),
            kind="outcome",
            parent_id=None,
            payload={"synthetic": "unrelated orphan"},
            observed_at=observed,
        )
    assert await outcomes(sessions, cutoff, FlipPolicy()) == 0
    assert await outcomes(sessions, utcnow(), FlipPolicy()) == 1
    assert await outcomes(sessions, utcnow(), FlipPolicy()) == 0


async def test_context_timeout_retries_once_in_same_snapshot_without_duplicate_decision(
    seeded, monkeypatch
):
    from sqlalchemy import text

    from app.flip import repository, worker

    _, sessions, cfg, _ = seeded
    monkeypatch.setattr(worker, "utcnow", lambda: AT)
    monkeypatch.setattr(repository, "utcnow", lambda: AT)
    original = worker.context
    snapshots, limits = [], []

    async def transient(session, *args):
        snapshots.append(await session.scalar(text("SELECT pg_current_snapshot()::text")))
        if len(snapshots) == 1:
            await session.execute(text("SET LOCAL statement_timeout='1ms'"))
            await session.execute(text("SELECT pg_sleep(0.03)"))
        limits.append(await session.scalar(text("SHOW statement_timeout")))
        return await original(session, *args)

    monkeypatch.setattr(worker, "context", transient)
    result = await worker.cycle(sessions, cfg, FlipPolicy(max_candidates=1))
    assert result["errors"] == 0
    assert result["input_read_retries"] == 1
    assert result["decisions_saved"] == 1
    assert len(snapshots) == 2 and snapshots[0] == snapshots[1]
    assert limits == ["5s"]
    async with sessions() as s:
        assert (
            await s.scalar(
                select(func.count())
                .select_from(FlipArtifact)
                .where(FlipArtifact.kind == "decision")
            )
            == 1
        )
