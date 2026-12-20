"""Read-only reporting on actual PostgreSQL; tests use dedicated *_test storage."""

# Imported pytest fixtures are intentionally injected as test parameters.
# ruff: noqa: F811
import json
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.accumulation_report import Window, build_report, capture_history_prefix, json_value
from app.models import Gift, LearningArtifact, ListingSnapshot, ValueInfoAttempt, ValueInfoRun
from tests.test_analytics import AT
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401
from tests.test_sales import AT as SALES_AT
from tests.test_sales_repository import sales_storage  # noqa: F401

pytestmark = pytest.mark.integration


async def read(sessions, window, at):
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        return await build_report(session, window, at)


async def test_both_clocks_partial_stale_counts_and_zero_history_mutation(seeded):
    _, sessions, _, data = seeded
    window = Window(start_at=AT - timedelta(hours=1), end_at=AT + timedelta(hours=72))
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        prefix = await capture_history_prefix(session, window.start_at)
        fingerprint = await capture_history_prefix(session, AT + timedelta(days=30))
    window.history_prefix = {"cutoff": window.start_at.isoformat(), "tables": prefix}
    expected = [
        quote for quote in data.quotes if quote.observed_at <= AT and quote.ingested_at <= AT
    ]
    report = await read(sessions, window, AT)
    assert report["status"] == "COLLECTING" and report["window_result"] == "NOT_COMPLETE"
    assert report["dataset"]["total_snapshots"] == len(expected)
    assert report["dataset"]["duplicate_listing_observation_keys"] == 0
    assert report["dataset"]["counts_are_repeated_observations_not_trades"]
    assert report["history_integrity"]["status"] == "PASS"
    assert any(not row["complete"] for row in report["collectors"]["scans"])
    assert report["history_sufficiency"]["status"] == "INSUFFICIENT_HISTORY"
    assert not report["safety"]["database_writes"]
    assert "synthetic-private-must-not-leak" not in json.dumps(report, default=json_value)
    stale_at = AT + timedelta(hours=2)
    stale = await read(sessions, window, stale_at)
    assert all(row["stale_ratio"] == 1 for row in stale["dataset"]["freshness_as_of"])
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        assert await capture_history_prefix(session, AT + timedelta(days=30)) == fingerprint
        with pytest.raises(ValueError, match="not_allowlisted"):
            await capture_history_prefix(session, AT, ("arbitrary_table",))


async def test_cutoff_missing_sources_immature_learning_and_delayed_outcomes(seeded):
    _, sessions, _, data = seeded
    window = Window(start_at=AT, end_at=AT + timedelta(seconds=90))
    q = data.quotes[0]
    async with sessions.begin() as session:
        # Observed in the future, ingested early: report must still exclude it.
        session.add(
            ListingSnapshot(
                listing_id=UUID(q.listing_id),
                run_id=UUID(q.run_id),
                currency="TON",
                status="listed",
                price=1,
                observed_at=AT + timedelta(seconds=100),
                ingested_at=AT + timedelta(seconds=80),
            )
        )
        for offset, recorded, error in ((60, 70, 0.1), (80, 100, 0.9), (100, 101, 0.8)):
            target = AT + timedelta(seconds=offset)
            session.add(
                LearningArtifact(
                    id=uuid4(),
                    kind="evaluation",
                    collection_id="42",
                    currency="TON",
                    horizon_seconds=60,
                    as_of=target,
                    target_at=target,
                    recorded_at=AT + timedelta(seconds=recorded),
                    payload={
                        "status": "available",
                        "model_id": None,
                        "absolute_log_error": error,
                        "baseline_absolute_log_error": error,
                    },
                )
            )
        session.add(
            LearningArtifact(
                id=uuid4(),
                kind="forecast",
                collection_id="42",
                currency="TON",
                horizon_seconds=3600,
                as_of=AT,
                recorded_at=AT,
                target_at=AT + timedelta(hours=1),
                payload={},
            )
        )
    result = await read(sessions, window, AT + timedelta(seconds=150))
    assert result["cutoff"] == window.end_at and result["status"] == "WINDOW_COMPLETE"
    assert not any(
        row["source"] == "telegram" and row["new_observations"] > 0
        for row in result["dataset"]["by_source_currency"]
    )
    feedback = result["learning"]["mature_recorded_feedback"]
    assert len(feedback) == 1 and feedback[0]["available_forecasts"] == 1
    assert feedback[0]["mae_log_macro"] == pytest.approx(0.1)
    assert not feedback[0]["model_tested"]
    assert feedback[0]["relative_improvement_vs_baseline"] == 0
    assert result["learning"]["unmatured_forecasts"] == 1
    assert result["signals_and_paper"]["paper_performance_status"] == "unknown"
    assert result["history_sufficiency"]["status"] == "INSUFFICIENT_HISTORY"


async def test_report_refuses_writeable_or_non_repeatable_transactions(seeded):
    _, sessions, _, _ = seeded
    window = Window(start_at=AT, end_at=AT + timedelta(days=3))
    async with sessions.begin() as session:
        with pytest.raises(ValueError, match="read_only"):
            await build_report(session, window, AT)
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        with pytest.raises(ValueError, match="repeatable_read"):
            await build_report(session, window, AT)


async def test_transaction_truth_separates_historical_claims_and_late_known_transitions(
    sales_storage,
):
    _, sessions, _ = sales_storage
    window = Window(start_at=SALES_AT + timedelta(minutes=2), end_at=SALES_AT + timedelta(hours=72))
    async with sessions.begin() as session:
        gid = await session.scalar(select(Gift.id))
        rid = await session.scalar(select(ValueInfoRun.id))
        session.add_all(
            [
                ValueInfoAttempt(
                    gift_id=gid,
                    run_id=rid,
                    method="payments.getUniqueStarGiftValueInfo",
                    observed_at=SALES_AT + timedelta(minutes=3),
                    ingested_at=SALES_AT + timedelta(minutes=3),
                ),
                ValueInfoAttempt(
                    gift_id=gid,
                    run_id=rid,
                    method="payments.getUniqueStarGift",
                    observed_at=SALES_AT + timedelta(minutes=6),
                    ingested_at=SALES_AT + timedelta(minutes=8),
                ),
            ]
        )
    statement = text(
        "SELECT md5(coalesce(string_agg(row_to_json(t)::text, '' ORDER BY id), '')) "
        "FROM official_sale_evidence t"
    )
    async with sessions() as session:
        before = await session.scalar(statement)
    early = await read(sessions, window, SALES_AT + timedelta(minutes=6))
    truth = early["transaction_truth"]
    assert truth["provider_poll_observations"]["total_as_of"] == 1
    assert truth["distinct_provider_last_sale_claims"]["total_as_of"] == 1
    assert truth["historical_or_unconfirmed_claims_without_new_transition"]["total_as_of"] == 1
    assert truth["new_official_transitions"]["total_as_of"] == 0
    assert truth["recorded_rpc_attempt_reservations"]["total_as_of"] == 1
    assert truth["owner_observations"]["total_as_of"] == 1
    assert (
        truth["historical_or_unconfirmed_claims_without_new_transition"]["newly_ingested_in_window"]
        == 0
    )
    assert "private-digest" not in json.dumps(early, default=json_value)
    late = (await read(sessions, window, SALES_AT + timedelta(minutes=8)))["transaction_truth"]
    assert late["provider_poll_observations"]["total_as_of"] == 2
    assert late["provider_poll_observations"]["newly_ingested_in_window"] == 1
    assert late["distinct_provider_last_sale_claims"]["total_as_of"] == 2
    assert late["historical_or_unconfirmed_claims_without_new_transition"]["total_as_of"] == 1
    assert late["new_official_transitions"]["total_as_of"] == 1
    assert late["new_official_transitions"]["newly_ingested_in_window"] == 1
    assert late["new_official_transitions"]["latest_event_at"] == SALES_AT + timedelta(minutes=3)
    assert late["new_official_transitions"]["latest_observed_at"] == SALES_AT + timedelta(minutes=6)
    assert late["native_execution_price_unknown"]["total_as_of"] == 1
    assert late["native_execution_amounts"] is None and late["realized_profit"] is None
    assert late["recorded_rpc_attempt_reservations"]["total_as_of"] == 2
    assert not late["complete_transaction_history"] and late["owner_change_is_not_sale"]
    async with sessions() as session:
        assert await session.scalar(statement) == before
