"""Immutable causal control research on a dedicated PostgreSQL database."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.domain import utcnow
from app.flip.repository import append_artifact
from app.flip.storage import FlipArtifact
from app.getgems import history_fact
from app.getgems_flow import service
from app.getgems_flow.controls import append_control_outcomes, compare_outcomes
from app.models import MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import persist_market_evidence
from tests.test_getgems_postgres import event
from tests.test_getgems_postgres import evidence_storage as getgems_storage

evidence_storage = getgems_storage
pytestmark = pytest.mark.integration


async def test_control_followup_idempotent_provider_only_and_zero_history_mutation(
    evidence_storage,
):
    _, sessions, _ = evidence_storage
    at = utcnow()
    start = at - timedelta(hours=2)
    raw = event(at)
    frozen = {
        "source_asset_id": raw["address"],
        "source_collection_id": raw["collectionAddress"],
        "knowledge_cutoff": start.isoformat(),
        "ask": "4",
        "currency": "TON",
    }
    key = uuid4()
    async with sessions.begin() as session:
        await persist_market_evidence(session, [history_fact(raw, at, "/v1/nfts/history/gifts")])
        await append_artifact(
            session,
            key=key,
            kind="decision",
            observed_at=start,
            payload={
                **frozen,
                "source_asset_id": "EQ" + "C" * 46,
                "controls": [frozen],
                "opportunity": {"decision": "WATCH"},
            },
        )
    async with sessions.begin() as session:
        decision = await session.get(FlipArtifact, key)
        assert await append_control_outcomes(session, decision, utcnow()) == 2
        assert await append_control_outcomes(session, decision, utcnow()) == 0
    async with sessions() as session:
        outcomes = (
            await session.scalars(select(FlipArtifact).where(FlipArtifact.kind == "outcome"))
        ).all()
        outcome = next(row for row in outcomes if row.payload["group"] == "control")
        selected = next(row for row in outcomes if row.payload["group"] == "selected")
        assert selected.payload["source_asset_id"] == "EQ" + "C" * 46
        assert selected.payload["status"] == "UNKNOWN_RIGHT_CENSORED"
        assert selected.payload["pair_key"] == outcome.payload["pair_key"] == str(key)
        compared = compare_outcomes(row.payload for row in outcomes)
        assert compared["paired_groups"] == 1
        assert compared["pairs"][0]["selected"]["negative_labels"] == 0
        assert len(outcome.payload["provider_sold_evidence_ids"]) == 1
        assert outcome.payload["execution_confirmed"] is False
        assert outcome.payload["profit"] is None
        assert outcome.payload["provider_sale_prices"][0]["price"] == "5"
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 1
        decision = await session.get(FlipArtifact, key)
        assert decision.payload["controls"] == [frozen]


async def test_absent_history_remains_unknown_and_row_limit_cannot_invent_negative(
    evidence_storage,
):
    _, sessions, _ = evidence_storage
    at = utcnow()
    start = at - timedelta(hours=2)
    raw = event(at)
    frozen = {
        "source_asset_id": raw["address"],
        "source_collection_id": raw["collectionAddress"],
        "knowledge_cutoff": start.isoformat(),
        "ask": "4",
        "currency": "TON",
    }
    key = uuid4()
    async with sessions.begin() as session:
        await append_artifact(
            session,
            key=key,
            kind="decision",
            observed_at=start,
            payload={**frozen, "source_asset_id": "EQ" + "C" * 46, "controls": [frozen]},
        )
    async with sessions.begin() as session:
        decision = await session.get(FlipArtifact, key)
        assert await append_control_outcomes(session, decision, utcnow()) == 2
    async with sessions() as session:
        outcome = await session.scalar(select(FlipArtifact).where(FlipArtifact.kind == "outcome"))
        assert outcome.payload["status"] == "UNKNOWN_RIGHT_CENSORED"
        assert outcome.payload["sale_absence_proven"] is False


async def test_late_provider_sale_appends_revision_without_freezing_unknown_forever(
    evidence_storage,
):
    _, sessions, _ = evidence_storage
    at = utcnow()
    start = at - timedelta(hours=2)
    raw = event(at)
    selected = {
        "source_asset_id": raw["address"],
        "source_collection_id": raw["collectionAddress"],
        "knowledge_cutoff": start.isoformat(),
        "ask": "4",
        "currency": "TON",
    }
    control = {**selected, "source_asset_id": "EQ" + "C" * 46}
    original = {**selected, "controls": [control], "opportunity": {"decision": "WATCH"}}
    key = uuid4()
    async with sessions.begin() as session:
        await append_artifact(
            session, key=key, kind="decision", observed_at=start, payload=original
        )
    async with sessions.begin() as session:
        decision = await session.get(FlipArtifact, key)
        first_evaluation = utcnow()
        assert await append_control_outcomes(session, decision, first_evaluation) == 2
        before = (
            await session.scalars(select(FlipArtifact).where(FlipArtifact.kind == "outcome"))
        ).all()
        unknown_selected = next(row for row in before if row.payload["group"] == "selected")
        prior_id = unknown_selected.id
        prior_payload = dict(unknown_selected.payload)
        assert prior_payload["status"] == "UNKNOWN_RIGHT_CENSORED"
    async with sessions.begin() as session:
        learned_at = utcnow()
        fact = history_fact(raw, learned_at, "/v1/nfts/history/gifts")
        assert fact["event_at"] <= start + timedelta(hours=1)
        assert fact["observed_at"] > first_evaluation
        assert await persist_market_evidence(session, [fact]) == 1
    async with sessions.begin() as session:
        decision = await session.get(FlipArtifact, key)
        assert await append_control_outcomes(session, decision, utcnow()) == 1
        assert await append_control_outcomes(session, decision, utcnow()) == 0
        # A past as-of replay still sees the old censored economic content.
        assert await append_control_outcomes(session, decision, first_evaluation) == 0
    async with sessions() as session:
        outcomes = (
            await session.scalars(select(FlipArtifact).where(FlipArtifact.kind == "outcome"))
        ).all()
        assert len(outcomes) == 3
        assert (await session.get(FlipArtifact, prior_id)).payload == prior_payload
        assert (await session.get(FlipArtifact, key)).payload == original
        comparison = compare_outcomes(row.payload for row in outcomes)
        assert comparison["pairs"][0]["selected"]["observed_provider_sold_hits"] == 1
        assert comparison["pairs"][0]["controls"]["negative_labels"] == 0
        assert all(row.payload["profit"] is None for row in outcomes)
        assert all(not row.payload["execution_confirmed"] for row in outcomes)


async def test_scheduled_control_followup_checkpoint_hourly_recheck_and_late_sale(
    evidence_storage, monkeypatch
):
    _, sessions, _ = evidence_storage
    at = utcnow() - timedelta(hours=3)
    start = at - timedelta(hours=2)
    raw = event(start + timedelta(minutes=90))
    selected = {
        "source_asset_id": raw["address"],
        "source_collection_id": raw["collectionAddress"],
        "knowledge_cutoff": start.isoformat(),
        "ask": "4",
        "currency": "TON",
        "model": "M",
        "backdrop": "B",
    }
    control = {**selected, "source_asset_id": "EQ" + "C" * 46}
    original = {
        **selected,
        "controls": [control],
        "opportunity": {"decision": "WATCH"},
        "decision_context_version": service.DECISION_CONTEXT_VERSION,
    }
    key = uuid4()
    # Historical synthetic fixture clocks model knowledge already present at T.
    async with sessions.begin() as session:
        session.add(
            FlipArtifact(
                id=key,
                kind="decision",
                version=service.VERSION,
                payload=original,
                observed_at=start,
                ingested_at=start,
            )
        )
    monkeypatch.setattr(service, "utcnow", lambda: at)
    assert await service.control_outcomes(sessions, at) == 2
    scope = "control-followup:" + str(key)
    async with sessions() as session:
        marker = await session.get(MarketplaceCheckpoint, ("getgems", scope))
        assert marker.observed_at == at
        assert marker.state["evaluated_at"] == at.isoformat()
        before = (
            await session.scalars(select(FlipArtifact).where(FlipArtifact.kind == "outcome"))
        ).all()
        prior = {row.id: dict(row.payload) for row in before}
        assert {row.payload["group"] for row in before} == {"selected", "control"}
    inside_hour = at + timedelta(minutes=30)
    monkeypatch.setattr(service, "utcnow", lambda: inside_hour)
    assert await service.control_outcomes(sessions, inside_hour) == 0
    async with sessions() as session:
        marker = await session.get(MarketplaceCheckpoint, ("getgems", scope))
        assert marker.observed_at == at
        assert marker.state["evaluated_at"] == at.isoformat()
    async with sessions.begin() as session:
        fact = history_fact(raw, inside_hour, "/v1/nfts/history/gifts")
        fact["ingested_at"] = inside_hour  # synthetic historical knowledge clock
        assert fact["event_at"] <= start + timedelta(hours=1)
        await persist_market_evidence(session, [fact])
    after_hour = at + timedelta(hours=1, seconds=1)
    monkeypatch.setattr(service, "utcnow", lambda: after_hour)
    assert await service.control_outcomes(sessions, after_hour) == 1
    async with sessions() as session:
        marker = await session.get(MarketplaceCheckpoint, ("getgems", scope))
        assert marker.observed_at == after_hour
        assert (await session.get(FlipArtifact, key)).payload == original
        for outcome_id, payload in prior.items():
            assert (await session.get(FlipArtifact, outcome_id)).payload == payload
        outcomes = (
            await session.scalars(select(FlipArtifact).where(FlipArtifact.kind == "outcome"))
        ).all()
        assert len(outcomes) == 3
        comparison = compare_outcomes(row.payload for row in outcomes)
        assert comparison["pairs"][0]["selected"]["observed_provider_sold_hits"] == 1
        assert comparison["pairs"][0]["controls"]["certified_no_sale"] == 0
        assert all(row.payload["profit"] is None for row in outcomes)


async def test_unmatched_watch_own_outcome_preserved_and_old_decision_immutable(evidence_storage):
    from copy import deepcopy

    _, sessions, _ = evidence_storage
    at = utcnow()
    start = at - timedelta(hours=2)
    raw = event(at)
    key = uuid4()
    payload = {
        "source_asset_id": raw["address"],
        "source_collection_id": raw["collectionAddress"],
        "knowledge_cutoff": start.isoformat(),
        "ask": "4",
        "currency": "TON",
        "controls": [],
        "control_status": "UNAVAILABLE",
        "opportunity": {"decision": "WATCH"},
        "decision_context_version": service.DECISION_CONTEXT_VERSION,
    }
    original = deepcopy(payload)
    async with sessions.begin() as s:
        await append_artifact(
            s, key=key, kind="decision", observed_at=start, payload=payload, version=service.VERSION
        )
        await persist_market_evidence(s, [history_fact(raw, at, "/v1/nfts/history/gifts")])
    async with sessions.begin() as s:
        decision = await s.get(FlipArtifact, key)
        assert await append_control_outcomes(s, decision, utcnow()) == 1
    async with sessions() as s:
        decision = await s.get(FlipArtifact, key)
        assert decision.payload == original
        outcomes = (
            await s.scalars(select(FlipArtifact).where(FlipArtifact.parent_id == key))
        ).all()
        assert len(outcomes) == 1
        assert outcomes[0].payload["group"] == "selected"
        assert outcomes[0].payload["control_status"] == "UNAVAILABLE"
        assert outcomes[0].payload["provider_sold_evidence_ids"]
        assert outcomes[0].payload["execution_confirmed"] is False
        result = compare_outcomes(r.payload for r in outcomes)
        assert result["pairs"] == []
        assert result["unpaired_signal_outcomes"][0]["selected"]["negative_labels"] == 0
