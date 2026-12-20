"""Research readers operate on dedicated *_test PostgreSQL only; no provider calls."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, select

from app.domain import utcnow
from app.flip.storage import FlipArtifact
from app.getgems import history_fact, quote_fact
from app.getgems_flow.research import (
    VERSION,
    ReadUnavailable,
    _read,
    coverage_certificates,
    research_snapshot,
    research_start,
    save_research,
    stored_research,
)
from app.models import MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import persist_market_evidence
from tests.test_getgems_postgres import event
from tests.test_getgems_postgres import evidence_storage as getgems_storage

evidence_storage = getgems_storage


def checkpoint(scope, start, end, known, exhausted=True):
    return SimpleNamespace(
        scope=scope,
        observed_at=known,
        state={
            "coverage_start": int(start.timestamp() * 1000),
            "completed_through": int(end.timestamp() * 1000),
            "requested_types": ["sold"] if "calibration" in scope else None,
            "provider_window_exhausted": exhausted,
        },
    )


def test_certificate_union_contiguous_only_and_known_clock():
    at = utcnow().replace(minute=0, second=0, microsecond=0)
    rows = [
        checkpoint(
            "history:calibration_sold_24h", at - timedelta(hours=3), at - timedelta(hours=2), at
        ),
        checkpoint("history:global_durable", at - timedelta(hours=2), at, at),
    ]
    certificates, _ = coverage_certificates(rows, ["collection"], "TON", at)
    assert len(certificates) == 3
    assert all(c.ingested_at == at for c in certificates)
    assert coverage_certificates(rows, ["collection"], "TON", at - timedelta(seconds=1))[0] == ()
    rows[1] = checkpoint("history:global_durable", at - timedelta(hours=1), at, at)
    certificates, _ = coverage_certificates(rows, ["collection"], "TON", at)
    assert len(certificates) == 2


def test_open_typed_cursor_cannot_certify_zero():
    at = utcnow().replace(minute=0, second=0, microsecond=0)
    row = checkpoint("history:calibration_sold_24h", at - timedelta(days=1), at, at, False)
    assert coverage_certificates([row], ["collection"], "TON", at)[0] == ()


@pytest.mark.integration
async def test_research_all_registry_causal_and_zero_mutation(evidence_storage):
    _, sessions, cfg = evidence_storage
    observed = utcnow() - timedelta(minutes=2)
    collection = "EQ" + "B" * 46
    facts = []
    for i in range(123):
        address = collection if i == 0 else "EQ" + f"{i:046d}"
        facts.append(
            quote_fact(
                {"address": address, "collectionAddress": address},
                observed,
                "/v1/gifts/collections",
                "collection_registry",
                1,
            )
        )
    facts.append(history_fact(event(observed), observed, "/v1/nfts/history/gifts"))
    async with sessions.begin() as session:
        await persist_market_evidence(session, facts)
    cutoff = utcnow()
    result = await research_snapshot(sessions, cfg, cutoff)
    assert result["registry_size"] == 123
    assert result["collections"][collection]["observed_provider_sold"] == 1
    assert result["collections"][collection]["coverage_state"] == "UNKNOWN"
    assert result["collections"][collection]["proposal"] is None
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MarketplaceEvidence)) == 124
        assert await session.scalar(select(func.count()).select_from(FlipArtifact)) == 0
    assert await save_research(sessions, result) is True
    assert await save_research(sessions, result) is False
    assert (await stored_research(sessions))["calibration_id"] == result["calibration_id"]
    assert (await stored_research(sessions, observed - timedelta(seconds=1)))["status"] == "UNKNOWN"


@pytest.mark.integration
async def test_keyset_multiple_pages_no_offset_or_skipped_clock_ties(evidence_storage):
    _, sessions, _ = evidence_storage
    observed = utcnow() - timedelta(minutes=2)
    facts = []
    for i in range(505):
        fact = history_fact(event(observed), observed, "/v1/nfts/history/gifts")
        fact["record_key"] = f"key{i}"
        facts.append(fact)
    async with sessions.begin() as session:
        await persist_market_evidence(session, facts)
    rows, capped = await _read(sessions, "history_sold", utcnow(), cap=2000)
    assert len(rows) == len({row.id for row in rows}) == 505
    assert capped is False


@pytest.mark.integration
async def test_certified_closed_hours_preserved_without_future_certificate(evidence_storage):
    _, sessions, cfg = evidence_storage
    at = utcnow().replace(minute=0, second=0, microsecond=0)
    observed = at - timedelta(minutes=1)
    collection = "EQ" + "B" * 46
    registry = quote_fact(
        {"address": collection, "collectionAddress": collection},
        observed,
        "/v1/gifts/collections",
        "collection_registry",
        1,
    )
    async with sessions.begin() as session:
        await persist_market_evidence(session, [registry])
        cert = checkpoint("history:calibration_sold_24h", at - timedelta(hours=24), at, at)
        session.add(
            MarketplaceCheckpoint(
                source="getgems", scope=cert.scope, state=cert.state, observed_at=cert.observed_at
            )
        )
    result = await research_snapshot(sessions, cfg)
    row = result["collections"][collection]
    assert row["certified_closed_hours"] == 24
    assert Decimal(row["sales_per_certified_hour"]["p50"]) == 0
    old = await research_snapshot(sessions, cfg, observed)
    assert old["registry_size"] == 0  # first ingestion was after the old cutoff


@pytest.mark.integration
async def test_fresh_window_excludes_stale_quote_history(evidence_storage):
    _, sessions, _ = evidence_storage
    observed = utcnow() - timedelta(minutes=2)
    collection = "EQ" + "B" * 46
    recent = quote_fact(
        {"address": "EQ" + "A" * 46, "collectionAddress": collection},
        observed,
        "/v1/nft",
        "listing_quote",
        1,
    )
    stale = quote_fact(
        {"address": "EQ" + "C" * 46, "collectionAddress": collection},
        observed - timedelta(days=2),
        "/v1/nft",
        "listing_quote",
        1,
    )
    async with sessions.begin() as session:
        await persist_market_evidence(session, [recent, stale])
    rows, capped = await _read(
        sessions, "listing_quote", utcnow(), since=observed - timedelta(minutes=1)
    )
    assert len(rows) == 1
    assert rows[0].source_asset_id == recent["source_asset_id"]
    assert capped is False


def test_declared_window_pending_completion_and_future_checkpoint():
    at = utcnow().replace(minute=0, second=0, microsecond=0)
    typed = checkpoint("history:calibration_sold_24h", at - timedelta(hours=24), at, at, False)
    assert research_start([typed], at) == at - timedelta(hours=24)
    typed.observed_at = at + timedelta(seconds=1)
    typed.state["coverage_start"] = int((at - timedelta(days=3)).timestamp() * 1000)
    assert research_start([typed], at) == at - timedelta(hours=24)
    typed.observed_at = at
    assert research_start([typed], at) == at - timedelta(days=3)


def test_safe_read_error_contains_only_source_kind():
    error = ReadUnavailable("history_sold")
    assert error.kind == "history_sold"
    assert str(error) == "RESEARCH_READ_UNAVAILABLE:history_sold"
    assert ReadUnavailable("private_sql_or_token").kind == "UNKNOWN"


@pytest.mark.integration
async def test_sold_window_observation_and_event_bounds(evidence_storage):
    _, sessions, _ = evidence_storage
    observed = utcnow() - timedelta(minutes=2)
    recent = history_fact(event(observed), observed, "/v1/nfts/history/gifts")
    old_event = event(observed - timedelta(days=3))
    old_event["hash"] = "b" * 64
    old = history_fact(old_event, observed, "/v1/nfts/history/gifts")
    async with sessions.begin() as session:
        await persist_market_evidence(session, [recent, old])
    cutoff = utcnow()
    start = cutoff - timedelta(hours=24)
    rows, capped = await _read(sessions, "history_sold", cutoff, since=start, event_since=start)
    assert len(rows) == 1
    assert rows[0].event_at >= start
    assert rows[0].observed_at >= start
    assert capped is False


@pytest.mark.integration
async def test_stored_research_current_pk_shortcut_and_causal_asof_fallback(evidence_storage):
    engine, sessions, _ = evidence_storage
    now = utcnow()
    old_id, current_id = uuid4(), uuid4()
    old_observed = now - timedelta(hours=2)
    current_observed = now - timedelta(hours=1)
    async with sessions.begin() as session:
        session.add_all(
            [
                FlipArtifact(
                    id=old_id,
                    kind="cycle",
                    version=VERSION,
                    payload={"calibration_id": "older-causal"},
                    observed_at=old_observed,
                    ingested_at=old_observed + timedelta(minutes=1),
                ),
                FlipArtifact(
                    id=current_id,
                    kind="cycle",
                    version=VERSION,
                    payload={"calibration_id": "current"},
                    observed_at=current_observed,
                    ingested_at=current_observed + timedelta(minutes=1),
                ),
                MarketplaceCheckpoint(
                    source="getgems",
                    scope="calibration",
                    observed_at=current_observed + timedelta(minutes=2),
                    state={"artifact_id": str(current_id)},
                ),
            ]
        )
    statements = []

    def trace(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM flip_artifacts" in statement:
            statements.append(statement)

    sqlalchemy_event.listen(engine.sync_engine, "before_cursor_execute", trace)
    try:
        current = await stored_research(sessions, now)
        assert current["calibration_id"] == "current"
        assert len(statements) == 1
        assert "flip_artifacts.id =" in statements[0]
        assert "ORDER BY" not in statements[0]
        statements.clear()
        historical = await stored_research(sessions, now - timedelta(minutes=90))
        assert historical["calibration_id"] == "older-causal"
        assert len(statements) == 1
        assert "ORDER BY" in statements[0]
    finally:
        sqlalchemy_event.remove(engine.sync_engine, "before_cursor_execute", trace)
