"""DB-only prospective research owned by the existing learning service."""

import asyncio
import json
import time
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import aliased

from app.domain import utcnow
from app.flip.diagnostics import input_error_code
from app.flip.engine import evaluate
from app.flip.models import FlipPolicy
from app.flip.repository import append_artifact, artifacts, context
from app.flip.storage import FlipArtifact
from app.flip.visual import visual_facts
from app.models import Listing, ListingSnapshot

LOCK = 719315501


def clean(value):
    return json.loads(json.dumps(value, default=str))


async def outcomes(sessions, at, policy):
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
        await s.execute(text("SET LOCAL work_mem='64MB'"))
        outcome = aliased(FlipArtifact)
        settled_ids = select(outcome.parent_id).where(
            outcome.kind == "outcome", outcome.parent_id.is_not(None)
        )
        pending_ids = (
            select(FlipArtifact.id)
            .where(
                FlipArtifact.kind == "decision",
                FlipArtifact.observed_at
                <= at
                - timedelta(seconds=policy.outcome_seconds + policy.analytics.stale_after_seconds),
                FlipArtifact.ingested_at <= at,
                FlipArtifact.id.not_in(settled_ids),
            )
            .order_by(FlipArtifact.observed_at, FlipArtifact.id)
            .limit(20)
            .cte("pending_flip_outcomes")
            .prefix_with("MATERIALIZED")
        )
        pending = (
            await s.scalars(
                select(FlipArtifact)
                .join(pending_ids, pending_ids.c.id == FlipArtifact.id)
                .order_by(FlipArtifact.observed_at, FlipArtifact.id)
            )
        ).all()
        for row in pending:
            horizon = row.observed_at + timedelta(seconds=policy.outcome_seconds)
            quote = await s.scalar(
                select(ListingSnapshot)
                .where(
                    ListingSnapshot.listing_id == UUID(row.payload["listing_id"]),
                    ListingSnapshot.observed_at > row.observed_at,
                    ListingSnapshot.observed_at >= horizon,
                    ListingSnapshot.observed_at
                    <= horizon + timedelta(seconds=policy.analytics.stale_after_seconds),
                    ListingSnapshot.observed_at <= at,
                    ListingSnapshot.ingested_at <= at,
                    ListingSnapshot.status == "listed",
                )
                .order_by(ListingSnapshot.observed_at, ListingSnapshot.ingested_at)
                .limit(1)
            )
            payload = {
                "decision_id": str(row.id),
                "horizon_at": horizon,
                "status": "ASK_PROXY_OBSERVED" if quote else "CENSORED_UNKNOWN",
                "snapshot_id": str(quote.id) if quote else None,
                "observed_ask_proxy": str(quote.price)
                if quote and quote.price is not None
                else None,
                "gross_ask_proxy_change": str(quote.price - Decimal(str(row.payload["ask"])))
                if quote and quote.price is not None and row.payload.get("ask") is not None
                else None,
                "sale": None,
                "fill": None,
                "realized_pnl": None,
                "execution_confirmed": False,
            }
            await append_artifact(
                s,
                key=uuid5(NAMESPACE_URL, f"flip_outcome:{row.id}"),
                kind="outcome",
                version=row.version,
                parent_id=row.id,
                gift_id=row.gift_id,
                collection_id=row.collection_id,
                payload=clean(payload),
                observed_at=at,
            )
    return len(pending)


async def current_candidate_ids(session, at, policy, cursor=None):
    """Rotate only causally visible fresh latest quotes; never walk expired inventory."""
    since = at - timedelta(seconds=policy.analytics.stale_after_seconds)
    latest = (
        select(
            ListingSnapshot.listing_id,
            ListingSnapshot.status,
            ListingSnapshot.price,
        )
        .where(
            ListingSnapshot.observed_at >= since,
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at >= since,
            ListingSnapshot.ingested_at <= at,
        )
        .distinct(ListingSnapshot.listing_id)
        .order_by(
            ListingSnapshot.listing_id,
            ListingSnapshot.observed_at.desc(),
            ListingSnapshot.ingested_at.desc(),
            ListingSnapshot.id.desc(),
        )
        .subquery()
    )
    query = (
        select(latest.c.listing_id)
        .where(latest.c.status == "listed", latest.c.price > 0)
        .order_by(latest.c.listing_id)
        .limit(policy.max_candidates)
    )
    ids = (
        await session.scalars(query.where(latest.c.listing_id > UUID(cursor)) if cursor else query)
    ).all()
    return ids or (await session.scalars(query)).all()


async def cycle(sessions, cfg, policy=None):
    policy = policy or FlipPolicy()
    at = utcnow()
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
        latest = await artifacts(s, "cycle", at, 1)
        prior = latest[0].payload if latest else {}
        if (
            latest
            and (at - latest[0].observed_at).total_seconds() < cfg.flip_research_interval_seconds
        ):
            return prior
        cursor = prior.get("last_listing_id")
        ids = await current_candidate_ids(s, at, policy, cursor)
    counts: Counter[str] = Counter()
    rejections: Counter[str] = Counter()
    errors, saved, read_retries = 0, 0, 0
    error_codes: Counter[str] = Counter()
    error_stages: Counter[str] = Counter()
    contexts = {}
    for key in ids:
        stage = "listing_lookup"
        started = time.monotonic()
        try:
            async with sessions.begin() as s:
                await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
                listing = await s.get(Listing, key)
                if listing is None:
                    raise LookupError("listing_unknown")
                group = (listing.collection_id, listing.currency)
                stage = "collection_context"
                if group not in contexts:
                    for attempt in range(2):
                        try:
                            # Retry transient IO once inside the SAME repeatable-
                            # read snapshot. A savepoint clears SQL cancellation
                            # without admitting a later visibility snapshot.
                            async with s.begin_nested():
                                loaded = await context(s, key, at, policy)
                            contexts[group] = loaded
                            break
                        except DBAPIError as error:
                            if attempt or input_error_code(error) != "DB_STATEMENT_TIMEOUT":
                                raise
                            read_retries += 1
                data, facts, coverage = contexts[group]
                stage = "visual_features"
                visuals = await visual_facts(s, [listing.gift_id], at)
                stage = "evaluate"
                result = evaluate(data, str(key), at, facts=facts, visuals=visuals, policy=policy)
                result["evidence_coverage"] = coverage
        except LookupError:
            result = {
                "id": str(uuid5(NAMESPACE_URL, f"flip_reject:{key}:{at.isoformat()}")),
                "listing_id": str(key),
                "knowledge_cutoff": at,
                "opportunity": {"decision": "SKIP", "reasons": ["NOT_OBSERVED_LISTED_AT_CUTOFF"]},
                "funnel": [
                    {"stage": "DISCOVERED", "reached": True, "result": "pass"},
                    {"stage": "REJECTED", "reached": True, "result": "recorded"},
                ],
                "paper_entry_created": False,
                "trading_enabled": False,
            }
        except Exception as error:
            errors += 1
            code = input_error_code(error)
            error_codes[code] += 1
            error_stages[stage] += 1
            # Source/DB failure is explicitly unavailable, never a negative market label.
            result = {
                "id": str(uuid5(NAMESPACE_URL, f"flip_error:{key}:{at.isoformat()}")),
                "listing_id": str(key),
                "knowledge_cutoff": at,
                "input_diagnostic": {
                    "code": code,
                    "stage": stage,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                    "basis": "operational_failure_not_market_label",
                },
                "opportunity": {"decision": "SKIP", "reasons": ["INPUT_UNAVAILABLE"]},
                "funnel": [
                    {"stage": "DISCOVERED", "reached": True, "result": "pass"},
                    {"stage": "REJECTED", "reached": True, "result": "unknown"},
                ],
                "paper_entry_created": False,
                "trading_enabled": False,
            }
        for funnel_stage in result["funnel"]:
            if funnel_stage["reached"]:
                counts[funnel_stage["stage"]] += 1
        rejections.update(result["opportunity"]["reasons"])
        async with sessions.begin() as s:
            saved += await append_artifact(
                s,
                key=UUID(result["id"]),
                kind="decision",
                version=policy.version,
                payload=clean(result),
                observed_at=at,
                gift_id=UUID(result["gift_id"]) if result.get("gift_id") else None,
                collection_id=result.get("collection_id"),
            )
    settled = await outcomes(sessions, utcnow(), policy)
    summary = {
        "at": at.isoformat(),
        "status": "PARTIAL" if errors else "OK",
        "discovered": len(ids),
        "decisions_saved": saved,
        "errors": errors,
        "input_read_retries": read_retries,
        "input_error_codes": dict(error_codes),
        "input_error_stages": dict(error_stages),
        "funnel": dict(counts),
        "rejections": dict(rejections),
        "outcomes_appended": settled,
        "last_listing_id": str(ids[-1]) if ids else None,
        "candidate_cap": policy.max_candidates,
        "interval_seconds": cfg.flip_research_interval_seconds,
        "coverage": "BOUNDED_ROTATING_SAMPLE",
        "paper_entries": 0,
        "trading_enabled": False,
    }
    async with sessions.begin() as s:
        await append_artifact(
            s,
            key=uuid5(NAMESPACE_URL, f"flip_cycle:{at.isoformat()}"),
            kind="cycle",
            version=policy.version,
            payload=summary,
            observed_at=at,
        )
    return summary


async def run_worker(engine, sessions, cfg):
    while True:
        try:
            async with engine.begin() as guard:
                acquired = await guard.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK}
                )
                if acquired:
                    await cycle(sessions, cfg)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # Isolated retry; no exception body in logs.
        await asyncio.sleep(30)
