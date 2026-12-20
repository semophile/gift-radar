"""Restart-safe research audits preserve sparse/partial evidence and source history."""

# ruff: noqa: F811

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from app.models import CollectionAlias, ListingSnapshot, SaleResearchArtifact
from app.sales.worker import cycle, cycle_bucket, run_worker, save_artifact
from tests.test_sales import AT
from tests.test_sales_repository import sales_storage  # noqa: F401


def test_due_buckets_are_stable_across_restart():
    assert cycle_bucket(AT, 3600) == cycle_bucket(AT + timedelta(seconds=1), 3600)
    assert cycle_bucket(AT + timedelta(hours=1), 3600) == cycle_bucket(AT, 3600) + 1


async def test_existing_lock_never_starts_second_research_cycle(monkeypatch):
    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def scalar(self, *args):
            return False

    class Engine:
        def connect(self):
            return Connection()

    async def prohibited(*args):
        pytest.fail("second research cycle started")

    async def stop(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr("app.sales.worker.cycle", prohibited)
    monkeypatch.setattr("app.sales.worker.asyncio.sleep", stop)
    from app.config import Settings

    with pytest.raises(asyncio.CancelledError):
        await run_worker(Engine(), None, Settings(_env_file=None))


@pytest.mark.integration
async def test_real_insufficient_audit_idempotent_and_history_untouched(sales_storage):
    engine, sessions, cfg = sales_storage
    at = AT + timedelta(days=1)
    async with sessions.begin() as session:
        session.add(
            CollectionAlias(
                source="telegram",
                source_collection_id="42",
                collection_id="42",
                mapping_evidence="synthetic_verified",
                created_at=AT,
            )
        )
        count_before = await session.scalar(select(func.count()).select_from(ListingSnapshot))
    await cycle(sessions, cfg, at)
    await cycle(sessions, cfg, at + timedelta(seconds=1))
    async with sessions.begin() as session:
        rows = (await session.scalars(select(SaleResearchArtifact))).all()
        scope = [r for r in rows if r.scope == "42:TON"]
        assert len(scope) == 1
        assert scope[0].status == "INSUFFICIENT_HISTORY"
        assert scope[0].payload["partial"] is True
        assert scope[0].payload["continuity_proof_count"] == 0
        assert scope[0].payload["probability"] is None
        assert (
            await session.scalar(select(func.count()).select_from(ListingSnapshot)) == count_before
        )
        assert len([r for r in rows if r.scope == "worker"]) == 1
    async with sessions.begin() as session:
        with pytest.raises(DBAPIError):
            async with session.begin_nested():
                await session.execute(SaleResearchArtifact.__table__.delete())


@pytest.mark.integration
async def test_per_scope_failure_persisted_without_exception_body(sales_storage, monkeypatch):
    _, sessions, cfg = sales_storage
    at = AT + timedelta(days=1)
    async with sessions.begin() as session:
        session.add(
            CollectionAlias(
                source="telegram",
                source_collection_id="42",
                collection_id="42",
                mapping_evidence="synthetic_verified",
                created_at=AT,
            )
        )

    async def fail(*args, **kwargs):
        raise RuntimeError("sensitive_response_body")

    monkeypatch.setattr("app.sales.worker.load_data", fail)
    await cycle(sessions, cfg, at)
    async with sessions.begin() as session:
        artifact = await session.scalar(
            select(SaleResearchArtifact).where(SaleResearchArtifact.scope == "42:TON")
        )
        assert artifact.status == "UNAVAILABLE"
        assert "sensitive" not in str(artifact.payload)
        assert artifact.payload["marketplace_calls"] == 0


@pytest.mark.integration
async def test_atomic_duplicate_artifact_and_new_bucket(sales_storage):
    _, sessions, _ = sales_storage
    payload = {"status": "INSUFFICIENT_HISTORY"}
    await save_artifact(sessions, "worker", 1, AT, payload)
    await save_artifact(sessions, "worker", 1, AT, {"status": "UNAVAILABLE"})
    await save_artifact(sessions, "worker", 2, AT + timedelta(hours=1), payload)
    async with sessions.begin() as session:
        rows = (
            await session.scalars(
                select(SaleResearchArtifact).order_by(SaleResearchArtifact.bucket)
            )
        ).all()
        assert len(rows) == 2
        assert rows[0].status == "INSUFFICIENT_HISTORY"
