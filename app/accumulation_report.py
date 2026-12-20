"""Sanitized DB-only accumulation report. Reading never starts a collector or learns."""

import argparse
import asyncio
import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import case, func, select, text

from app.analytics.engine import View
from app.analytics.models import AnalyticsCapacityError, Currency, Dataset, Policy
from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.learning.models import LearningPolicy
from app.models import (
    CollectionAlias,
    CollectionSnapshot,
    CollectorRun,
    LearningArtifact,
    Listing,
    ListingSnapshot,
    OfficialSaleEvidence,
    OwnerObservation,
    PaperOrder,
    PaperTrade,
    ProviderReportedLastSaleRow,
    ProviderValueSnapshot,
    ResearchArtifact,
    Signal,
    SimulationArtifact,
    ValueInfoAttempt,
)
from app.repository import analytics_data
from app.research.diagnostics import diagnose
from app.research.models import SufficiencyRules
from app.simulation.models import BacktestResult, Strategy
from app.simulation.signals import generate

SOURCES = ("telegram", "portals", "tonnel")
HISTORY_TABLES = (
    "listing_snapshots",
    "gift_attributes",
    "collection_snapshots",
    "market_snapshots",
    "attribute_snapshots",
    "sales",
    "offers",
)
CODE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")


class Window(BaseModel):
    start_at: AwareDatetime
    end_at: AwareDatetime
    interval_seconds: int = Field(default=300, ge=1, le=86400)
    stale_after_seconds: int = Field(default=900, ge=1, le=86400)
    sources: tuple[str, ...] = SOURCES
    baseline: dict[str, Any] = Field(default_factory=dict)
    history_prefix: dict[str, Any] | None = None

    @model_validator(mode="after")
    def valid_window(self):
        if not self.start_at < self.end_at:
            raise ValueError("strict_chronological_window_required")
        if (self.end_at - self.start_at).total_seconds() > 7 * 86400:
            raise ValueError("window_exceeds_seven_days")
        if not self.sources or any(source not in SOURCES for source in self.sources):
            raise ValueError("unknown_source")
        self.start_at = self.start_at.astimezone(UTC)
        self.end_at = self.end_at.astimezone(UTC)
        return self


def cutoff_for(window: Window, now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("aware_now_required")
    if now < window.start_at:
        raise ValueError("collection_window_not_started")
    return min(now.astimezone(UTC), window.end_at)


def safe_code(value: Any, unknown: str = "unknown") -> str:
    return value if isinstance(value, str) and CODE.fullmatch(value) else unknown


def run_gaps(
    dates: list[datetime], start: datetime, cutoff: datetime, interval_seconds: int
) -> dict:
    """Long start-to-start intervals are observation gaps, never market outages."""
    ordered = sorted(set(d for d in dates if d <= cutoff))
    previous = [d for d in ordered if d <= start]
    inside = [d for d in ordered if start < d <= cutoff]
    anchor = previous[-1] if previous else start
    pairs = list(zip([anchor, *inside], [*inside, cutoff], strict=True))
    intervals = [(min(right, cutoff) - max(left, start)).total_seconds() for left, right in pairs]
    return {
        "long_gap_count": sum(seconds > 2 * interval_seconds for seconds in intervals),
        "maximum_observed_gap_seconds": max(intervals, default=0),
        "last_run_age_seconds": (cutoff - ordered[-1]).total_seconds() if ordered else None,
        "missing_source": not ordered,
        "nominal_interval_seconds": interval_seconds,
        "long_gap_threshold_seconds": 2 * interval_seconds,
        "includes_window_boundaries": True,
        "basis": "observed_run_start_gaps_not_proof_of_market_unavailability",
    }


async def capture_history_prefix(session, cutoff: datetime, tables=HISTORY_TABLES) -> dict:
    """Hash source history in PostgreSQL; raw rows and private fields never leave DB."""
    result = {}
    for table in tables:
        if table not in HISTORY_TABLES:
            raise ValueError("history_prefix_table_not_allowlisted")
        row = (
            (
                await session.execute(
                    text(
                        "SELECT count(*) AS count, "
                        "md5(coalesce(string_agg(row_to_json(t)::text, '' ORDER BY id), '')) "
                        "AS digest "
                        f"FROM (SELECT * FROM {table} WHERE ingested_at <= :cutoff) t"
                    ),
                    {"cutoff": cutoff},
                )
            )
            .mappings()
            .one()
        )
        result[table] = dict(row)
    return result


def counts_from_rows(rows) -> list[dict]:
    return [dict(row) for row in rows]


async def growth(session, window: Window, at: datetime) -> dict:
    valid = (ListingSnapshot.observed_at <= at, ListingSnapshot.ingested_at <= at)
    dimensions = (Listing.source, ListingSnapshot.currency)
    rows = (
        (
            await session.execute(
                select(
                    Listing.source,
                    ListingSnapshot.currency,
                    func.count().label("snapshots"),
                    func.count(func.distinct(Listing.id)).label("unique_listings"),
                    func.count(func.distinct(Listing.gift_id)).label("unique_gifts"),
                    func.min(ListingSnapshot.ingested_at).label("first_ingested_at"),
                    func.max(ListingSnapshot.ingested_at).label("last_ingested_at"),
                    func.max(ListingSnapshot.observed_at).label("last_observed_at"),
                    func.sum(
                        case((ListingSnapshot.ingested_at >= window.start_at, 1), else_=0)
                    ).label("new_observations"),
                )
                .join(Listing, Listing.id == ListingSnapshot.listing_id)
                .where(*valid)
                .group_by(*dimensions)
                .order_by(*dimensions)
            )
        )
        .mappings()
        .all()
    )
    total = sum(row["snapshots"] for row in rows)
    bucket = func.date_trunc("hour", ListingSnapshot.ingested_at).label("hour")
    hourly = (
        (
            await session.execute(
                select(bucket, *dimensions, func.count().label("new_observations"))
                .join(Listing, Listing.id == ListingSnapshot.listing_id)
                .where(*valid, ListingSnapshot.ingested_at >= window.start_at)
                .group_by(bucket, *dimensions)
                .order_by(bucket, *dimensions)
            )
        )
        .mappings()
        .all()
    )
    latest_query = (
        select(
            ListingSnapshot.listing_id,
            Listing.source,
            ListingSnapshot.currency,
            ListingSnapshot.observed_at,
            ListingSnapshot.status,
        )
        .join(Listing, Listing.id == ListingSnapshot.listing_id)
        .where(*valid)
    )
    latest = (
        latest_query.distinct(ListingSnapshot.listing_id)
        .order_by(
            ListingSnapshot.listing_id,
            ListingSnapshot.observed_at.desc(),
            ListingSnapshot.ingested_at.desc(),
            ListingSnapshot.id,
        )
        .subquery()
    )
    ages = func.extract("epoch", at - latest.c.observed_at)
    stale = ages > window.stale_after_seconds
    freshness = (
        (
            await session.execute(
                select(
                    latest.c.source,
                    latest.c.currency,
                    func.count().label("latest_observed_listings"),
                    func.sum(case((stale, 1), else_=0)).label("stale_listings"),
                    func.avg(case((stale, 1.0), else_=0.0)).label("stale_ratio"),
                    func.max(latest.c.observed_at).label("latest_observed_at"),
                    func.min(ages).label("freshest_age_seconds"),
                )
                .group_by(latest.c.source, latest.c.currency)
                .order_by(latest.c.source, latest.c.currency)
            )
        )
        .mappings()
        .all()
    )
    unique_gifts = await session.scalar(
        select(func.count(func.distinct(Listing.gift_id)))
        .join(ListingSnapshot, ListingSnapshot.listing_id == Listing.id)
        .where(*valid)
    )
    duplicate_query = select(ListingSnapshot.listing_id, ListingSnapshot.observed_at)
    duplicates = (
        duplicate_query.where(*valid)
        .group_by(ListingSnapshot.listing_id, ListingSnapshot.observed_at)
        .having(func.count() > 1)
        .subquery()
    )
    baseline = window.baseline.get("snapshot_count")
    return {
        "total_snapshots": total,
        "new_observations_in_window": sum(row["new_observations"] for row in rows),
        "baseline_snapshot_count": baseline if isinstance(baseline, int) else None,
        "growth_since_manifest_baseline": total - baseline if isinstance(baseline, int) else None,
        "unique_gifts_observed": unique_gifts,
        "by_source_currency": counts_from_rows(rows),
        "hourly_growth": counts_from_rows(hourly),
        "freshness_as_of": counts_from_rows(freshness),
        "stale_after_seconds": window.stale_after_seconds,
        "freshness_basis": "latest_known_observation_per_listing_not_actual_market_availability",
        "duplicate_listing_observation_keys": await session.scalar(
            select(func.count()).select_from(duplicates)
        ),
        "counts_are_repeated_observations_not_trades": True,
        "growth_clock": "ingested_at_with_observed_at_and_ingested_at_not_after_cutoff",
    }


async def runs(session, window: Window, at: datetime) -> dict:
    status = case(
        (CollectorRun.ended_at <= at, CollectorRun.status),
        else_="running_or_unknown_at_cutoff",
    ).label("status_at_cutoff")
    rows = (
        (
            await session.execute(
                select(CollectorRun.source, status, func.count().label("count"))
                .where(CollectorRun.started_at >= window.start_at, CollectorRun.started_at <= at)
                .group_by(CollectorRun.source, status)
                .order_by(CollectorRun.source, status)
            )
        )
        .mappings()
        .all()
    )
    errors = (
        await session.execute(
            select(CollectorRun.source, CollectorRun.error_code, func.count())
            .where(
                CollectorRun.started_at >= window.start_at,
                CollectorRun.ended_at <= at,
                CollectorRun.status.in_(("failed", "unavailable", "cancelled")),
            )
            .group_by(CollectorRun.source, CollectorRun.error_code)
        )
    ).all()
    gaps = {}
    for source in window.sources:
        before = await session.scalar(
            select(func.max(CollectorRun.started_at)).where(
                CollectorRun.source == source, CollectorRun.started_at <= window.start_at
            )
        )
        dates = list(
            (
                await session.scalars(
                    select(CollectorRun.started_at)
                    .where(
                        CollectorRun.source == source,
                        CollectorRun.started_at > window.start_at,
                        CollectorRun.started_at <= at,
                    )
                    .order_by(CollectorRun.started_at)
                )
            ).all()
        )
        gaps[source] = run_gaps(
            ([before] if before else []) + dates, window.start_at, at, window.interval_seconds
        )
    scans = (
        (
            await session.execute(
                select(
                    CollectionSnapshot.source,
                    CollectionSnapshot.currency,
                    CollectionSnapshot.complete,
                    func.count().label("scan_observations"),
                )
                .where(
                    CollectionSnapshot.observed_at <= at,
                    CollectionSnapshot.ingested_at <= at,
                    CollectionSnapshot.ingested_at >= window.start_at,
                )
                .group_by(
                    CollectionSnapshot.source,
                    CollectionSnapshot.currency,
                    CollectionSnapshot.complete,
                )
                .order_by(
                    CollectionSnapshot.source,
                    CollectionSnapshot.currency,
                    CollectionSnapshot.complete,
                )
            )
        )
        .mappings()
        .all()
    )
    return {
        "status_counts": [
            {
                "source": safe_code(row["source"]),
                "status": safe_code(row["status_at_cutoff"]),
                "count": row["count"],
            }
            for row in rows
        ],
        "errors": [
            {"source": safe_code(s), "code": safe_code(c), "count": n} for s, c, n in errors
        ],
        "gaps": gaps,
        "scans": counts_from_rows(scans),
        "partial_scans_are_successful_partial_observations_not_complete_markets": True,
        "historical_heartbeat": None,
        "historical_heartbeat_reason": "collector_state_is_mutable_current_projection",
    }


async def learning(session, start: datetime, at: datetime) -> dict:
    row = LearningArtifact
    valid = (row.as_of <= at, row.recorded_at <= at)
    counts = dict(
        (
            await session.execute(
                select(row.kind, func.count())
                .where(
                    *valid,
                    row.recorded_at >= start,
                )
                .group_by(row.kind)
            )
        ).all()
    )
    available = row.payload["status"].as_string() == "available"
    dims = (
        row.collection_id,
        row.currency,
        row.horizon_seconds,
        row.payload["model_id"].as_string().label("model_id"),
    )
    bucket = func.date_trunc("hour", row.target_at)
    hourly_query = select(
        *dims,
        bucket.label("hour"),
        func.count().label("total"),
        func.sum(case((available, 1), else_=0)).label("available"),
        func.avg(case((available, row.payload["absolute_log_error"].as_float()))).label("error"),
        func.avg(case((available, row.payload["baseline_absolute_log_error"].as_float()))).label(
            "baseline_error"
        ),
    ).where(*valid, row.kind == "evaluation", row.target_at <= at, row.target_at >= start)
    hourly = hourly_query.group_by(*dims, bucket).subquery()
    grouped = (
        hourly.c.collection_id,
        hourly.c.currency,
        hourly.c.horizon_seconds,
        hourly.c.model_id,
    )
    feedback = (
        (
            await session.execute(
                select(
                    *grouped,
                    func.sum(hourly.c.available).label("available_forecasts"),
                    func.sum(hourly.c.total - hourly.c.available).label("unavailable_forecasts"),
                    func.sum(case((hourly.c.available > 0, 1), else_=0)).label(
                        "independent_hour_buckets"
                    ),
                    func.avg(hourly.c.error).label("mae_log_macro"),
                    func.avg(hourly.c.baseline_error).label("baseline_mae_log_macro"),
                )
                .group_by(*grouped)
                .order_by(*grouped)
                .limit(1001)
            )
        )
        .mappings()
        .all()
    )
    if len(feedback) > 1000:
        raise ValueError("learning_metrics_capacity_exceeded")
    feedback_rows = counts_from_rows(feedback)
    for item in feedback_rows:
        error, baseline = item["mae_log_macro"], item["baseline_mae_log_macro"]
        item["relative_improvement_vs_baseline"] = (
            1 - error / baseline if error is not None and baseline and baseline > 0 else None
        )
        item["model_tested"] = item["model_id"] is not None
    models = (
        select(
            row.collection_id,
            row.currency,
            row.horizon_seconds,
            row.recorded_at,
            row.payload["status"].as_string().label("status"),
            row.payload["independent_ticks"].as_integer().label("independent_ticks"),
            func.row_number()
            .over(
                partition_by=(row.collection_id, row.currency, row.horizon_seconds),
                order_by=(row.recorded_at.desc(), row.id),
            )
            .label("rank"),
        )
        .where(*valid, row.kind == "model")
        .subquery()
    )
    latest = (
        (
            await session.execute(
                select(models)
                .where(models.c.rank == 1)
                .order_by(models.c.collection_id, models.c.currency, models.c.horizon_seconds)
                .limit(1001)
            )
        )
        .mappings()
        .all()
    )
    if len(latest) > 1000:
        raise ValueError("learning_model_scopes_capacity_exceeded")
    pending = await session.scalar(
        select(func.count()).where(
            *valid,
            row.kind == "forecast",
            row.recorded_at >= start,
            row.target_at > at,
        )
    )
    return {
        "artifact_counts_recorded_in_window": counts,
        "unmatured_forecasts": pending,
        "mature_recorded_feedback": feedback_rows,
        "latest_models": [
            {k: safe_code(v) if k == "status" else v for k, v in dict(item).items() if k != "rank"}
            for item in latest
        ],
        "metrics_basis": "macro_mean_per_UTC_target_hour_scope_currency_horizon_model",
        "target": "future_robust_observed_ask_proxy_not_sales",
        "sales_prediction_quality": None,
        "realized_profit": None,
        "baseline_predictions_do_not_prove_model_improvement": True,
    }


def code_counts(values: Any) -> dict[str, int]:
    if not isinstance(values, dict):
        return {}
    result: Counter[str] = Counter()
    for key, value in values.items():
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[safe_code(key)] += value
    return dict(result)


def research_summary(row, window: Window) -> dict:
    payload = row["summary"] or {}
    diagnostics = payload.get("diagnostics", {})
    return {
        "id": str(row["id"]),
        "collection_id": row["collection_id"],
        "currency": row["currency"],
        "start": row["start"],
        "end": row["end"],
        "recorded_at": row["created_at"],
        "precedes_collection_window": row["end"] < window.start_at,
        "history_sufficient": row["history_sufficient"] is True,
        "signals": safe_count(payload.get("signals")),
        "intents": safe_count(payload.get("intents")),
        "hypothetical_fills": safe_count(payload.get("hypothetical_fills")),
        "exits": safe_count(payload.get("exits")),
        "rejection_funnel": code_counts(diagnostics.get("funnel")),
        "first_rejections": code_counts(diagnostics.get("first_rejections")),
        "fill_rejections": code_counts(diagnostics.get("fill_rejections")),
        "basis": "stored_research_on_declared_history_not_current_execution",
    }


def safe_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


async def paper_and_signals(session, window: Window, at: datetime) -> dict:
    signal_kind = Signal.decomposition["kind"].as_string()
    signals = (
        await session.execute(
            select(
                signal_kind,
                func.count(),
            )
            .where(
                Signal.observed_at >= window.start_at,
                Signal.observed_at <= at,
                Signal.ingested_at <= at,
            )
            .group_by(signal_kind)
        )
    ).all()
    orders = (
        await session.execute(
            select(PaperOrder.state, func.count())
            .where(
                PaperOrder.observed_at >= window.start_at,
                PaperOrder.observed_at <= at,
                PaperOrder.ingested_at <= at,
            )
            .group_by(PaperOrder.state)
        )
    ).all()
    trade_side = PaperTrade.execution_evidence["side"].as_string()
    sides = (
        await session.execute(
            select(trade_side, func.count())
            .where(
                PaperTrade.observed_at >= window.start_at,
                PaperTrade.observed_at <= at,
                PaperTrade.ingested_at <= at,
            )
            .group_by(trade_side)
        )
    ).all()
    saved = await session.scalar(
        select(func.count()).where(
            SimulationArtifact.created_at >= window.start_at,
            SimulationArtifact.created_at <= at,
            SimulationArtifact.end <= at,
        )
    )
    research = await session.execute(
        select(
            ResearchArtifact.id,
            ResearchArtifact.collection_id,
            ResearchArtifact.currency,
            ResearchArtifact.start,
            ResearchArtifact.end,
            ResearchArtifact.created_at,
            ResearchArtifact.payload["history_sufficient"].as_boolean().label("history_sufficient"),
            ResearchArtifact.payload["full_history_baseline"].label("summary"),
        )
        .where(ResearchArtifact.created_at <= at, ResearchArtifact.end <= at)
        .order_by(ResearchArtifact.created_at.desc(), ResearchArtifact.id)
        .limit(21)
    )
    summaries = [research_summary(row, window) for row in research.mappings().all()]
    return {
        "stored_signal_counts": {safe_code(k): n for k, n in signals},
        "stored_paper_order_states": {safe_code(k): n for k, n in orders},
        "stored_hypothetical_entries": dict(sides).get("buy", 0),
        "stored_hypothetical_exits": dict(sides).get("sell", 0),
        "stored_simulation_artifacts_recorded_in_window": saved,
        "paper_performance_status": "available_stored_simulation" if saved else "unknown",
        "absence_of_stored_entries_is_not_proof_that_no_opportunity_existed": True,
        "research_evidence": summaries[:20],
        "research_evidence_truncated": len(summaries) > 20,
        "new_window_rejection_funnel": "available_in_research_evidence"
        if any(not row["precedes_collection_window"] for row in summaries[:20])
        else None,
        "real_trades": None,
        "real_net_profit": None,
        "fees": "unknown",
        "FX": "unavailable",
    }


async def build_report(session, window: Window, now: datetime) -> dict:
    """Caller owns the READ ONLY, REPEATABLE READ transaction."""
    at = cutoff_for(window, now)
    if await session.scalar(text("SHOW transaction_read_only")) != "on":
        raise ValueError("report_requires_read_only_transaction")
    if await session.scalar(text("SHOW transaction_isolation")) != "repeatable read":
        raise ValueError("report_requires_repeatable_read_transaction")
    dataset = await growth(session, window, at)
    prefix: dict[str, Any] = {"status": "unknown", "reason": "baseline_prefix_not_provided"}
    if window.history_prefix:
        prior = window.history_prefix
        prefix_cutoff = datetime.fromisoformat(prior["cutoff"])
        if prefix_cutoff.tzinfo is None or prefix_cutoff > window.start_at:
            raise ValueError("history_prefix_cutoff_must_precede_window")
        actual = await capture_history_prefix(session, prefix_cutoff, prior["tables"])
        prefix = {
            "status": "PASS" if actual == prior["tables"] else "FAIL",
            "cutoff": prefix_cutoff,
            "tables": {
                table: {"count": actual[table]["count"], "unchanged": actual[table] == expected}
                for table, expected in prior["tables"].items()
            },
        }
    db_bytes = await session.scalar(text("SELECT pg_database_size(current_database())"))
    baseline_bytes = window.baseline.get("database_bytes")
    elapsed = (at - window.start_at).total_seconds()
    rules, policy = SufficiencyRules(), LearningPolicy()
    observed_sources = {
        row["source"] for row in dataset["by_source_currency"] if row["new_observations"] > 0
    }
    return {
        "version": "local-72h-accumulation-v1",
        "generated_at": now.astimezone(UTC),
        "status": "COLLECTING" if at < window.end_at else "WINDOW_COMPLETE",
        "window_result": "NOT_COMPLETE" if at < window.end_at else "COMPLETED_OBSERVATION_WINDOW",
        "start_at": window.start_at,
        "end_at": window.end_at,
        "cutoff": at,
        "elapsed_seconds": elapsed,
        "remaining_seconds": max(0, (window.end_at - at).total_seconds()),
        "database": {
            "current_bytes": db_bytes,
            "baseline_bytes": baseline_bytes if isinstance(baseline_bytes, int) else None,
            "growth_bytes": db_bytes - baseline_bytes if isinstance(baseline_bytes, int) else None,
            "size_measured_at_generation_not_historical_asof": True,
        },
        "dataset": dataset,
        "collectors": await runs(session, window, at),
        "learning": await learning(session, window.start_at, at),
        "signals_and_paper": await paper_and_signals(session, window, at),
        "transaction_truth": await transaction_truth(session, window.start_at, at),
        "history_integrity": prefix,
        "history_sufficiency": {
            "status": "INSUFFICIENT_HISTORY"
            if elapsed < rules.minimum_window_seconds
            else "UNKNOWN_REQUIRES_CHRONOLOGICAL_RESEARCH_VALIDATION",
            "window_elapsed_is_not_evidence_of_statistical_sufficiency": True,
            "sources_without_new_observations": sorted(set(window.sources) - observed_sources),
            "research_minimum_window_seconds": rules.minimum_window_seconds,
            "additional_window_seconds_lower_bound": max(0, rules.minimum_window_seconds - elapsed),
            "learning_train_minimum_seconds": policy.minimum_train_seconds,
            "learning_each_validation_minimum_seconds": policy.minimum_validation_seconds,
            "learning_validation_windows": 2,
            "requirements_are_existing_policy_not_relaxed": True,
        },
        "vps_recommendation": "not_evaluated_until_window_complete"
        if at < window.end_at
        else "requires_review_of_quality_gaps_and_local_uptime_not_profit",
        "safety": {
            "database_writes": False,
            "collectors_started": False,
            "marketplace_calls": 0,
            "thresholds_changed": False,
            "real_execution": False,
        },
        "limitations": [
            "observations_not_trades",
            "partial_scans_not_complete_market",
            "listing_disappearance_is_not_sale",
            "unknown_fees_fx_and_actual_fills",
            "ask_prediction_quality_is_not_profit",
            "72_hours_does_not_prove_learned_edge",
            "stored_paper_results_do_not_imply_live_execution",
        ],
    }


async def transaction_truth(session, start: datetime, at: datetime) -> dict:
    """Separate historical claims from new transitions without rows/owners leaving DB."""

    async def count_history(model, event_clock=None, *extra):
        fields = [
            func.count().label("total_as_of"),
            func.coalesce(func.sum(case((model.ingested_at >= start, 1), else_=0)), 0).label(
                "newly_ingested_in_window"
            ),
            func.max(model.observed_at).label("latest_observed_at"),
            func.max(model.ingested_at).label("latest_ingested_at"),
        ]
        if event_clock is not None:
            fields.append(func.max(event_clock).label("latest_event_at"))
        statement = select(*fields).where(model.observed_at <= at, model.ingested_at <= at, *extra)
        result = dict((await session.execute(statement)).mappings().one())
        latest = result["latest_observed_at"]
        result["observation_age_seconds"] = (at - latest).total_seconds() if latest else None
        return result

    official = OfficialSaleEvidence
    claim = ProviderReportedLastSaleRow
    new_classification = official.classification.in_(
        (
            "CONFIRMED_OFFICIAL_SALE",
            "CONFIRMED_LISTING_EXECUTION",
        )
    )
    confirms_claim = (
        select(official.id)
        .where(
            official.gift_id == claim.gift_id,
            official.event_at == claim.occurred_at,
            official.venue == case((claim.venue == "fragment", "fragment"), else_="unknown"),
            official.observed_at <= at,
            official.ingested_at <= at,
            new_classification,
        )
        .exists()
    )
    polls = await count_history(ProviderValueSnapshot)
    all_claims = await count_history(claim, claim.occurred_at)
    historical = await count_history(claim, claim.occurred_at, ~confirms_claim)
    transitions = await count_history(official, official.event_at, new_classification)
    native_unknown = await count_history(
        official,
        official.event_at,
        new_classification,
        (official.native_execution_price.is_(None) | official.native_execution_currency.is_(None)),
    )
    owners = await count_history(OwnerObservation)
    attempts = await count_history(ValueInfoAttempt)
    attempt_method = (
        (
            await session.execute(
                select(
                    ValueInfoAttempt.method,
                    func.count().label("total_as_of"),
                    func.coalesce(
                        func.sum(case((ValueInfoAttempt.ingested_at >= start, 1), else_=0)), 0
                    ).label("newly_ingested_in_window"),
                )
                .where(ValueInfoAttempt.observed_at <= at, ValueInfoAttempt.ingested_at <= at)
                .group_by(ValueInfoAttempt.method)
                .order_by(ValueInfoAttempt.method)
            )
        )
        .mappings()
        .all()
    )
    return {
        "status": "AVAILABLE",
        "as_of": at,
        "provider_poll_observations": polls,
        "distinct_provider_last_sale_claims": all_claims,
        "historical_or_unconfirmed_claims_without_new_transition": historical,
        "new_official_transitions": transitions,
        "owner_observations": owners,
        "recorded_rpc_attempt_reservations": attempts,
        "rpc_attempts_by_method": [
            {**dict(row), "method": safe_code(row["method"])} for row in attempt_method
        ],
        "rpc_attempt_basis": "durable_pre_invocation_reservations_not_completed_RPCs",
        "unrecorded_legacy_rpc_calls": None,
        "native_execution_price_unknown": native_unknown,
        "native_execution_amounts": None,
        "provider_fiat_claim_is_not_native_execution_price": True,
        "historical_claim_is_not_new_official_transition": True,
        "owner_change_is_not_sale": True,
        "complete_transaction_history": False,
        "realized_profit": None,
    }


def point_diagnostics(
    data: Dataset, collection_id: str, currency: Currency, at: datetime, strategy: Strategy
) -> dict:
    """One as-of diagnostic tick, no orders, fills, backtest or threshold sweep."""
    batch = generate(View(data, collection_id, currency, at, strategy.analytics), strategy.signals)
    empty_simulation = BacktestResult(
        id="ephemeral-diagnostic",
        version=strategy.version,
        collection_id=collection_id,
        currency=currency,
        start=at,
        end=at,
        strategy=strategy,
        dataset_digest="not_persisted",
        signals=batch.items,
        orders=(),
        positions=(),
        trades=(),
        equity=(),
        metrics={},
        candidate_scans_truncated=batch.candidates_truncated,
        limitations=(),
    )
    diagnostics = diagnose(data, empty_simulation)
    return {
        "collection_id": collection_id,
        "currency": currency,
        "status": "PARTIAL" if diagnostics.candidate_scan_truncated else "AVAILABLE",
        "as_of": at,
        "signal_counts": code_counts(diagnostics.signal_counts),
        "analytic_gates_funnel": {
            k: v
            for k, v in code_counts(diagnostics.funnel).items()
            if k not in {"intents", "hypothetical_fills", "exits"}
        },
        "first_rejections": code_counts(diagnostics.first_rejections),
        "unknown_counts": code_counts(diagnostics.unknown_counts),
        "distributions": {
            key: value.model_dump(mode="json") for key, value in diagnostics.distributions.items()
        },
        "stale_ratio": diagnostics.stale_ratio,
        "outlier_frequency": diagnostics.outlier_frequency,
        "agreement_coverage": diagnostics.agreement_coverage,
        "candidates_available": batch.candidates_available,
        "candidates_checked": batch.candidates_checked,
        "candidates_truncated": diagnostics.candidate_scan_truncated,
        "intents": None,
        "hypothetical_fills": None,
        "exits": None,
        "basis": "one_current_asof_tick_not_72h_strategy_performance",
    }


async def current_diagnostics(sessions, cfg: Settings, at: datetime) -> dict:
    start = at - timedelta(hours=6)
    verified = select(CollectionAlias.collection_id).where(CollectionAlias.created_at <= at)
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        scope_query = (
            select(Listing.collection_id, ListingSnapshot.currency)
            .join(ListingSnapshot, ListingSnapshot.listing_id == Listing.id)
            .where(
                Listing.collection_id.in_(verified),
                ListingSnapshot.currency.in_(("TON", "XTR")),
                ListingSnapshot.observed_at <= at,
                ListingSnapshot.ingested_at <= at,
                ListingSnapshot.ingested_at >= start,
            )
            .distinct()
        )
        scopes = (
            await session.execute(
                scope_query.order_by(Listing.collection_id, ListingSnapshot.currency)
            )
        ).all()
    collections = sorted({collection for collection, _ in scopes})
    selected = set(collections[:6])
    strategy = Strategy(
        analytics=Policy(
            stale_after_seconds=cfg.analytics_stale_seconds,
            max_source_skew_seconds=cfg.analytics_max_skew_seconds,
            minimum_comparables=cfg.analytics_min_comparables,
        )
    )
    items = []
    for collection, currency in scopes:
        if collection not in selected:
            continue
        try:
            # A failed optional query does not poison the core report's transaction.
            async with sessions.begin() as session:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                await session.execute(text("SET LOCAL statement_timeout = '15000'"))
                data = await analytics_data(
                    session,
                    collection,
                    currency,
                    at,
                    start,
                    cfg.research_max_rows,
                    compact_attributes=True,
                )
            item = await asyncio.to_thread(
                point_diagnostics, data, collection, currency, at, strategy
            )
        except asyncio.CancelledError:
            raise
        except AnalyticsCapacityError:
            item = {
                "collection_id": collection,
                "currency": currency,
                "status": "CAPACITY_BLOCKED",
                "value": None,
                "reason": "configured_analytics_capacity_exceeded_no_silent_sampling",
            }
        except Exception as exc:
            item = {
                "collection_id": collection,
                "currency": currency,
                "status": "UNAVAILABLE",
                "value": None,
                "reason": type(exc).__name__,
            }
        items.append(item)
    return {
        "enabled": True,
        "as_of": at,
        "lookback_start": start,
        "history_includes_last_known_carry_in_for_stale_detection": True,
        "maximum_history_rows_per_scope": cfg.research_max_rows,
        "maximum_collections": 6,
        "collections_available": len(collections),
        "collections_analyzed": len(selected),
        "scopes_available": len(scopes),
        "scopes_analyzed": len(items),
        "scopes_truncated": len(collections) > 6,
        "items": items,
        "orders_created": False,
        "database_writes": False,
        "thresholds_changed": False,
        "full_backtest_or_threshold_sweep": False,
        "basis": "point_in_time_proxy_separate_from_whole_window_stored_evidence",
    }


async def execute(
    window: Window,
    now: datetime | None = None,
    settings: Settings | None = None,
    diagnostics: bool = False,
):
    at = now or utcnow()
    cfg = settings or Settings()
    engine, sessions = database(cfg)
    try:
        async with sessions.begin() as session:
            await session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            await session.execute(text("SET LOCAL statement_timeout = '30000'"))
            result = await build_report(session, window, at)
        result["optional_current_diagnostics"] = (
            await current_diagnostics(sessions, cfg, cutoff_for(window, at))
            if diagnostics
            else {"enabled": False, "status": "not_requested"}
        )
        return result
    finally:
        await engine.dispose()


def json_value(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError("unsupported_report_value")


def markdown_report(report: dict) -> str:
    data = report["dataset"]
    truth = report.get("transaction_truth", {})
    claims = truth.get("historical_or_unconfirmed_claims_without_new_transition", {})
    transitions = truth.get("new_official_transitions", {})
    return "\n".join(
        [
            "# Gift Radar local collection report",
            "",
            f"Status: **{report['status']} / {report['window_result']}**",
            "",
            f"UTC window: {report['start_at']} to {report['end_at']}.",
            f"Data cutoff (both observation and ingestion clocks): {report['cutoff']}.",
            "",
            f"Snapshots visible: {data['total_snapshots']}; new observations in window: "
            f"{data['new_observations_in_window']}; "
            f"unique observed gifts: {data['unique_gifts_observed']}.",
            f"History sufficiency: **{report['history_sufficiency']['status']}**.",
            "",
            "Transaction truth (historical claims are separate from new transitions):",
            f"Historical/unconfirmed distinct claims: {claims.get('total_as_of', 'unknown')}; "
            f"new official transitions: {transitions.get('total_as_of', 'unknown')}.",
            "Provider fiat values do not establish native execution prices or realized profit.",
            "",
            "Counts include repeated listing observations; they are not transactions or sales.",
            "Partial scans do not describe the whole market. Missing observations are not sales.",
            "Learning compares only already recorded mature ask-proxy outcomes with baseline.",
            "No stored paper entries does not prove that no opportunities existed.",
            "Fees, actual fills, realized profit and FX remain unknown.",
            "",
            "See the adjacent JSON for per-source growth, run gaps, freshness, "
            "mature model feedback,",
            "stored research/rejection evidence and retained source-history integrity.",
            "",
        ]
    )


def main():
    parser = argparse.ArgumentParser(description="DB-only 72-hour accumulation report")
    parser.add_argument(
        "--window", type=Path, default=Path(".local-runtime/collection-72h-window.json")
    )
    parser.add_argument(
        "--output", type=Path, default=Path("docs/evidence/collection-72h-report.json")
    )
    parser.add_argument(
        "--diagnostics",
        action="store_true",
        help="Bounded optional as-of signal/rejection tick, no backtest or DB writes",
    )
    args = parser.parse_args()
    try:
        window = Window.model_validate_json(args.window.read_text(encoding="utf-8-sig"))
        report = asyncio.run(execute(window, diagnostics=args.diagnostics))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(report, indent=2, default=json_value, allow_nan=False)
        temporary = args.output.with_suffix(args.output.suffix + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(args.output)
        args.output.with_suffix(".md").write_text(markdown_report(report), encoding="utf-8")
        print(
            json.dumps(
                {
                    "status": report["status"],
                    "window_result": report["window_result"],
                    "snapshot_count": report["dataset"]["total_snapshots"],
                    "history_sufficiency": report["history_sufficiency"]["status"],
                    "database_writes": False,
                    "marketplace_calls": 0,
                }
            )
        )
    except Exception as exc:
        print("accumulation_report_failed=" + type(exc).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
