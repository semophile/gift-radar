"""Independent DB-only learning loop. It never instantiates a marketplace collector."""

import asyncio
from collections import Counter
from datetime import datetime, timedelta
from math import ceil
from time import perf_counter
from uuid import UUID

from sqlalchemy import select, text

from app.analytics.models import AnalyticsCapacityError
from app.config import Settings
from app.domain import utcnow
from app.learning.features import FEATURE_NAMES, examples, frames
from app.learning.integrity import code_digest
from app.learning.models import Forecast, LearningPolicy, ModelReport, identifier
from app.learning.prediction import drift, evaluate, forecast
from app.learning.training import train
from app.models import CollectionAlias, LearningArtifact, Listing, ListingSnapshot
from app.repository import (
    analytics_data,
    learning_artifacts,
    pending_learning_forecasts,
    persist_learning,
    recorded_learning_examples,
)

WORKER_LOCK = 719306010


class BootstrapMetrics:
    """Bounded SQL-reader telemetry; never includes raw payloads or errors."""

    def __init__(self):
        self.counts: Counter = Counter()
        self.records: list[dict] = []
        self.limit = 256

    async def read(self, sessions, cfg, collection, currency, at, start, horizon):
        self.counts["attempts"] += 1
        record = dict(
            collection_id=collection,
            currency=currency,
            horizon_seconds=horizon,
            as_of=at.isoformat(),
            request_start=start.isoformat(),
        )
        began = perf_counter()
        try:
            data = await read_data(sessions, cfg, collection, currency, at, start)
            record.update(
                outcome="completed",
                quotes=len(data.quotes),
                attributes=len(data.attributes),
                scans=len(data.scans),
            )
            self.counts["completed"] += 1
            return data
        except AnalyticsCapacityError:
            record["outcome"] = "capacity_refused"
            self.counts["capacity_refused"] += 1
            raise
        except Exception as exc:
            state = getattr(getattr(exc, "orig", None), "sqlstate", None)
            outcome = "timed_out" if state == "57014" else "errored"
            record.update(outcome=outcome, sqlstate=state, error_code=type(exc).__name__)
            self.counts[outcome] += 1
            raise
        finally:
            # Cancellation still propagates; incomplete attempts are not successes.
            if "outcome" in record:
                record["duration_seconds"] = round(perf_counter() - began, 6)
                if len(self.records) < self.limit:
                    self.records.append(record)
                else:
                    self.counts["records_omitted"] += 1

    def payload(self):
        durations = sorted(r["duration_seconds"] for r in self.records)
        slowest = max(self.records, key=lambda r: r["duration_seconds"], default=None)
        return dict(
            **{
                key: self.counts[key]
                for key in (
                    "attempts",
                    "completed",
                    "timed_out",
                    "errored",
                    "capacity_refused",
                    "records_omitted",
                )
            },
            records=self.records,
            duration_population="recorded_sql_reader_attempts",
            p50_seconds=durations[ceil(len(durations) * 0.5) - 1] if durations else None,
            p95_seconds=durations[ceil(len(durations) * 0.95) - 1] if durations else None,
            max_seconds=durations[-1] if durations else None,
            slowest_scope=slowest,
        )


async def worker_event(sessions, at: datetime, state: str, details: dict):
    payload = dict(
        id=identifier("worker", at, state),
        as_of=at.isoformat(),
        state=state,
        mode="paper",
        marketplace_calls=0,
        trading_enabled=False,
        **details,
    )
    async with sessions.begin() as session:
        await persist_learning(session, "worker", payload)


async def read_data(sessions, cfg: Settings, collection: str, currency, at, start=None):
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout = '30000'"))
        return await analytics_data(
            session,
            collection,
            currency,
            at,
            start,
            cfg.learning_max_history_rows,
            compact_attributes=True,
        )


async def settle(sessions, cfg: Settings, at: datetime, policy: LearningPolicy) -> Counter:
    stats: Counter = Counter()
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout = '15000ms'"))
        pending = await pending_learning_forecasts(session, at, 200)
    cache = {}
    heartbeat = perf_counter()
    for index, raw in enumerate(pending):
        if perf_counter() - heartbeat >= 30:
            await worker_event(
                sessions,
                utcnow(),
                "evaluating",
                {"stage": "mature_forecasts", "processed": index, "pending": len(pending)},
            )
            heartbeat = perf_counter()
        value = Forecast.model_validate(raw)
        key = (value.collection_id, value.currency, value.target_at)
        try:
            if key not in cache:
                data = await read_data(sessions, cfg, *key)
                cache[key], _ = await asyncio.to_thread(frames, data, *key, policy)
            result = evaluate(value, cache[key].get(value.cohort.key), at)
            async with sessions.begin() as session:
                await persist_learning(session, "evaluation", result.model_dump(mode="json"))
            stats["evaluated_" + result.status] += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            stats["evaluation_retry_pending"] += 1
    return stats


async def cycle(sessions, cfg: Settings, policy: LearningPolicy | None = None) -> dict:
    cycle_began = perf_counter()
    policy = policy or LearningPolicy()
    at = utcnow()
    await worker_event(sessions, at, "evaluating", {"stage": "pending_forecasts"})
    stats = await settle(sessions, cfg, at, policy)
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        scopes = (
            await session.execute(
                select(Listing.collection_id, Listing.currency)
                .where(
                    Listing.collection_id.in_(
                        select(CollectionAlias.collection_id).where(
                            CollectionAlias.created_at <= at,
                        )
                    ),
                    Listing.currency.in_(("TON", "XTR")),
                    select(ListingSnapshot.id)
                    .where(
                        ListingSnapshot.listing_id == Listing.id,
                        ListingSnapshot.currency == Listing.currency,
                        ListingSnapshot.observed_at <= at,
                        ListingSnapshot.ingested_at <= at,
                        ListingSnapshot.ingested_at >= at - timedelta(days=policy.lookback_days),
                    )
                    .exists(),
                )
                .distinct()
                .order_by(Listing.collection_id, Listing.currency)
            )
        ).all()
    states = []
    bootstrap_metrics = BootstrapMetrics()
    implementation = code_digest()
    for collection, currency in scopes:
        stage = "current_data"
        horizon = None
        try:
            current_at = utcnow()
            current_data = await read_data(sessions, cfg, collection, currency, current_at)
            current, diagnostics = await asyncio.to_thread(
                frames,
                current_data,
                collection,
                currency,
                current_at,
                policy,
            )
            history = None
            for horizon in policy.horizons:
                async with sessions.begin() as session:
                    reports = await learning_artifacts(
                        session, "model", at, collection, currency, horizon, 10
                    )
                if (
                    not reports
                    or reports[0]["result"]["policy"] != policy.model_dump(mode="json")
                    or reports[0]["result"].get("research", {}).get("code_digest") != implementation
                    or (at - reports[0]["recorded_at"]).total_seconds()
                    >= cfg.learning_train_seconds
                ):
                    await worker_event(
                        sessions,
                        utcnow(),
                        "training",
                        {
                            "collection_id": collection,
                            "currency": currency,
                            "horizon_seconds": horizon,
                        },
                    )
                    async with sessions.begin() as session:
                        await session.execute(text("SET TRANSACTION READ ONLY"))
                        rows = await recorded_learning_examples(
                            session,
                            collection,
                            currency,
                            horizon,
                            at,
                            at - timedelta(days=policy.lookback_days),
                            policy.max_rows,
                            version=policy.version,
                            feature_count=len(FEATURE_NAMES),
                        )
                    diag: dict[str, int | float | str] = {"recorded_forecast_examples": len(rows)}
                    if len(rows) < 20:
                        # Bounded bootstrap only. Sustained training reads compact frozen examples,
                        # so growing raw history needn't be loaded again each time.
                        stage = "historical_bootstrap"
                        try:
                            if history is None:
                                history = await bootstrap_metrics.read(
                                    sessions,
                                    cfg,
                                    collection,
                                    currency,
                                    at,
                                    at - timedelta(days=2),
                                    horizon,
                                )
                            rows, diag = await asyncio.to_thread(
                                examples, history, collection, currency, at, horizon, policy
                            )
                            diag["historical_bootstrap"] = 1
                        except AnalyticsCapacityError:
                            # Refuse oversized bootstrap without starving fresh baseline
                            # forecasts. Keep only actually recorded examples; no truncation
                            # or fabricated labels, and all training requirements unchanged.
                            diag["historical_bootstrap_capacity_refused"] = 1
                            stats["bootstrap_capacity_refused"] += 1
                    stage = "training"
                    report = await asyncio.to_thread(
                        train, rows, collection, currency, horizon, at, policy, diag
                    )
                    async with sessions.begin() as session:
                        recorded = await persist_learning(
                            session, "model", report.model_dump(mode="json")
                        )
                    reports.insert(
                        0, {"recorded_at": recorded, "result": report.model_dump(mode="json")}
                    )
                    stats["models_" + report.status] += 1
                parsed = [ModelReport.model_validate(r["result"]) for r in reports]
                stage = "forecast"
                candidate = next(
                    (r for r in parsed if r.status == "SHADOW_VALIDATED"),
                    next((r for r in parsed if r.status == "EXPERIMENTAL"), None),
                )
                candidate_available = next(
                    (
                        r["recorded_at"]
                        for r in reports
                        if candidate and r["result"]["id"] == candidate.id
                    ),
                    None,
                )
                async with sessions.begin() as session:
                    errors = await learning_artifacts(
                        session, "evaluation", at, collection, currency, horizon, 3000
                    )
                drifted = (
                    drift([r["result"] for r in errors], candidate.id, policy)
                    if candidate
                    else False
                )
                # Training may take minutes; only make forecasts for data current at recording time.
                now = utcnow()
                if (candidate_available and candidate_available > current_at) or (
                    now - current_at
                ).total_seconds() > policy.analytics.stale_after_seconds:
                    current_data = await read_data(sessions, cfg, collection, currency, now)
                    current, _ = await asyncio.to_thread(
                        frames,
                        current_data,
                        collection,
                        currency,
                        now,
                        policy,
                    )
                    current_at = now
                planned = []
                for frame in current.values():
                    bucket = int(frame.as_of.timestamp()) // cfg.learning_forecast_seconds
                    forecast_id = identifier(
                        "forecast",
                        policy.version,
                        collection,
                        currency,
                        horizon,
                        bucket,
                        frame.cohort.key,
                    )
                    planned.append((frame, bucket, forecast_id))
                existing_ids: set[UUID] = set()
                if planned:
                    async with sessions.begin() as session:
                        existing_ids = set(
                            (
                                await session.scalars(
                                    select(LearningArtifact.id).where(
                                        LearningArtifact.id.in_(
                                            [UUID(key) for _, _, key in planned]
                                        )
                                    )
                                )
                            ).all()
                        )
                for frame, bucket, forecast_id in planned:
                    if (
                        utcnow() - frame.as_of
                    ).total_seconds() > policy.analytics.stale_after_seconds:
                        stats["forecast_skipped_processing_stale"] += 1
                        continue
                    if UUID(forecast_id) in existing_ids:
                        stats["idempotent_forecasts_skipped"] += 1
                        continue
                    value = await asyncio.to_thread(
                        forecast,
                        frame,
                        horizon,
                        bucket,
                        policy,
                        candidate,
                        drifted,
                        candidate_available,
                    )
                    async with sessions.begin() as session:
                        await persist_learning(session, "forecast", value.model_dump(mode="json"))
                    stats["forecasts_" + value.mode] += 1
                states.append(
                    dict(
                        collection_id=collection,
                        currency=currency,
                        horizon_seconds=horizon,
                        status=parsed[0].status if parsed else "INSUFFICIENT_HISTORY",
                        rows=parsed[0].rows if parsed else 0,
                        independent_ticks=parsed[0].independent_ticks if parsed else 0,
                        fresh_cohorts=len(current),
                        drifted=drifted,
                        diagnostics=dict(diagnostics),
                    )
                )
        except asyncio.CancelledError:
            raise
        except AnalyticsCapacityError:
            stats["scope_capacity_refused"] += 1
            states.append(
                dict(collection_id=collection, currency=currency, status="CAPACITY_BLOCKED")
            )
        except Exception as exc:
            # No exception body or request/session data enters reports/logs.
            stats["scope_error"] += 1
            states.append(
                dict(
                    collection_id=collection,
                    currency=currency,
                    status="LEARNING_SCOPE_ERROR",
                    error_code=type(exc).__name__,
                    error_stage=stage,
                    horizon_seconds=horizon,
                    as_of=at.isoformat(),
                    request_start=(at - timedelta(days=2)).isoformat()
                    if stage == "historical_bootstrap"
                    else None,
                    sqlstate=getattr(getattr(exc, "orig", None), "sqlstate", None),
                )
            )
    result = dict(
        scopes=states,
        training_cutoff=at.isoformat(),
        cycle_duration_seconds=round(perf_counter() - cycle_began, 6),
        counters=dict(stats),
        verified_collection_scopes=len(scopes),
        policy=policy.model_dump(mode="json"),
        historical_bootstrap_metrics=bootstrap_metrics.payload(),
    )
    await worker_event(sessions, utcnow(), "waiting", result)
    return result


async def run_worker(engine, sessions, cfg: Settings):
    while True:
        try:
            async with engine.connect() as lock:
                # This is a session advisory lock, not a transaction lock. A
                # lifelong implicit transaction pins PostgreSQL's old snapshots
                # and blocks concurrent index validation/autovacuum progress.
                lock = await lock.execution_options(isolation_level="AUTOCOMMIT")
                acquired = await lock.scalar(
                    text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK}
                )
                if not acquired:
                    await asyncio.sleep(cfg.learning_poll_seconds)
                    continue
                try:
                    while True:
                        try:
                            await cycle(sessions, cfg)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            await worker_event(sessions, utcnow(), "storage_or_worker_error", {})
                        await asyncio.sleep(cfg.learning_poll_seconds)
                finally:
                    await lock.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK}
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(cfg.learning_poll_seconds)
