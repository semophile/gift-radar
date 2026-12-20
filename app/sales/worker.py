"""Independent bounded DB-only shadow audit inside the existing learning service."""

import asyncio
import json
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.config import Settings
from app.domain import utcnow
from app.models import CollectionAlias, Listing, ListingSnapshot, SaleResearchArtifact, SystemEvent
from app.sales.api import load_data
from app.sales.research import from_sales_data, run_research
from app.sales.research_models import SaleResearchPolicy

# 719306011 serializes learning-artifact writes in repository.persist_learning.
# Worker ownership must not hold that write mutex for an entire research cycle.
WORKER_LOCK = 719306012


def cycle_bucket(at: datetime, interval: int) -> int:
    return int(at.timestamp()) // interval


async def save_artifact(sessions, scope: str, bucket: int, at: datetime, payload: dict):
    async with sessions.begin() as session:
        await session.execute(
            insert(SaleResearchArtifact)
            .values(
                scope=scope,
                bucket=bucket,
                observed_at=at,
                ingested_at=utcnow(),
                status=payload["status"],
                payload=payload,
            )
            .on_conflict_do_nothing(index_elements=["scope", "bucket"])
        )


async def cycle(sessions, cfg: Settings, at: datetime | None = None) -> dict:
    at = at or utcnow()
    bucket = cycle_bucket(at, cfg.sales_research_interval_seconds)
    await fragment_cycle(sessions, cfg, at, bucket)
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout = '30000'"))
        completed = await session.scalar(
            select(SaleResearchArtifact.id).where(
                SaleResearchArtifact.scope == "worker", SaleResearchArtifact.bucket == bucket
            )
        )
        if completed is not None:
            return {
                "status": "NOT_DUE",
                "bucket": bucket,
                "marketplace_calls": 0,
                "trading_enabled": False,
            }
        scope_query = (
            select(Listing.collection_id, ListingSnapshot.currency)
            .join(ListingSnapshot, ListingSnapshot.listing_id == Listing.id)
            .where(
                Listing.collection_id.in_(
                    select(CollectionAlias.collection_id).where(CollectionAlias.created_at <= at)
                ),
                ListingSnapshot.observed_at <= at,
                ListingSnapshot.ingested_at <= at,
                ListingSnapshot.currency.in_(("TON", "XTR")),
            )
            .distinct()
            .order_by(Listing.collection_id, ListingSnapshot.currency)
        )
        scope_count = await session.scalar(select(func.count()).select_from(scope_query.subquery()))
        scope_count = scope_count or 0
        offset = (bucket * cfg.sales_research_max_scopes) % scope_count if scope_count else 0
        scopes = (
            await session.execute(scope_query.offset(offset).limit(cfg.sales_research_max_scopes))
        ).all()
        if len(scopes) < min(scope_count, cfg.sales_research_max_scopes):
            scopes += (
                await session.execute(
                    scope_query.limit(min(scope_count, cfg.sales_research_max_scopes) - len(scopes))
                )
            ).all()
        done = set(
            (
                await session.scalars(
                    select(SaleResearchArtifact.scope).where(SaleResearchArtifact.bucket == bucket)
                )
            ).all()
        )
    states = []
    # Rotation prevents a permanently excluded scope when capacity is reached.
    truncated = scope_count > cfg.sales_research_max_scopes
    selected = scopes[: cfg.sales_research_max_scopes]
    for collection, currency in selected:
        scope = f"{collection}:{currency}"
        if scope in done:
            continue
        try:
            async with asyncio.timeout(cfg.analytics_timeout_seconds):
                async with sessions.begin() as session:
                    await session.execute(
                        text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    )
                    await session.execute(text("SET LOCAL statement_timeout = '30000'"))
                    data = await load_data(
                        session, collection, currency, at, cfg.analytics_max_rows
                    )
            research = await asyncio.to_thread(from_sales_data, data, at)
            policy = SaleResearchPolicy(max_rows=cfg.analytics_max_rows)
            # Existing pure engine applies all unchanged gates before invoking CatBoost (CPU1).
            report = await asyncio.to_thread(
                run_research, research, collection, currency, at, policy
            )
            payload = report.model_dump(mode="json")
            latest = max((q.observed_at for q in data.analytics.quotes), default=None)
            payload.update(
                episode_count=len(research.episodes),
                outcome_count=len(research.outcomes),
                continuity_proof_count=len(research.continuity),
                latest_source_observed_at=latest.isoformat() if latest else None,
                source_age_seconds=(at - latest).total_seconds() if latest else None,
                partial=True,
                scope_capacity_reached=truncated,
                marketplace_calls=0,
                trading_enabled=False,
            )
            if len(json.dumps(payload).encode()) > cfg.sales_research_max_artifact_bytes:
                payload = {"status": "CAPACITY_EXCEEDED", "reason": "artifact_size_limit"}
        except asyncio.CancelledError:
            raise
        except Exception:
            payload = {
                "status": "UNAVAILABLE",
                "reason": "scope_read_or_research_failure",
                "marketplace_calls": 0,
                "trading_enabled": False,
            }
        await save_artifact(sessions, scope, bucket, at, payload)
        states.append({"scope": scope, "status": payload["status"]})
    summary = {
        "status": "WAITING",
        "scopes": states,
        "scope_capacity_reached": truncated,
        "marketplace_calls": 0,
        "trading_enabled": False,
    }
    await save_artifact(sessions, "worker", bucket, at, summary)
    return summary


async def fragment_cycle(sessions, cfg: Settings, at: datetime, bucket: int):
    from app.learning.fragment_proxy import SCOPE, audit
    from app.learning.models import LearningPolicy

    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout = '30000'"))
        prior = await session.scalar(
            select(SaleResearchArtifact.id).where(
                SaleResearchArtifact.scope == SCOPE, SaleResearchArtifact.bucket == bucket
            )
        )
        if prior is not None:
            return
        rows = (
            await session.scalars(
                select(SystemEvent)
                .where(
                    SystemEvent.source == "fragment",
                    SystemEvent.kind == "fragment_research_observation",
                    SystemEvent.observed_at <= at,
                    SystemEvent.ingested_at <= at,
                )
                .order_by(SystemEvent.observed_at.desc())
                .limit(1001)
            )
        ).all()
    try:
        policy = LearningPolicy(max_rows=cfg.analytics_max_rows)
        payload = await asyncio.to_thread(audit, rows[:1000], at, policy)
        payload["event_capacity_reached"] = len(rows) > 1000
        if len(json.dumps(payload).encode()) > cfg.sales_research_max_artifact_bytes:
            payload = {"status": "CAPACITY_EXCEEDED", "reason": "fragment_artifact_size"}
    except asyncio.CancelledError:
        raise
    except Exception:
        payload = {"status": "UNAVAILABLE", "reason": "fragment_proxy_research_failure"}
    await save_artifact(sessions, SCOPE, bucket, at, payload)


async def run_worker(engine, sessions, cfg: Settings):
    while True:
        try:
            async with engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                acquired = await connection.scalar(
                    text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK}
                )
                if acquired:
                    try:
                        await cycle(sessions, cfg)
                    finally:
                        await connection.execute(
                            text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK}
                        )
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # No exception bodies: storage recovery is retried independently.
        await asyncio.sleep(min(60, cfg.sales_research_interval_seconds))
