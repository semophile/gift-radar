import asyncio
import time

import structlog
from sqlalchemy import select

from app.adapters.base import MarketAdapter, SourceUnavailable
from app.config import Settings
from app.domain import utcnow
from app.models import CollectorRun, SystemEvent
from app.repository import (
    TelegramIdentityConflict,
    persist_batch,
    put_catalogue,
    put_collection_mappings,
)

log = structlog.get_logger()

VALUE_ERROR_CODES = {
    "Conflicting duplicate listing in batch": "conflicting_batch_listing",
    "Conflicting canonical identities; manual reconciliation required": (
        "canonical_identity_conflict"
    ),
    "Source alias conflicts with verified identity": "source_alias_identity_conflict",
    "Conflicting gift identity": "gift_identity_conflict",
    "Conflicting Telegram identity": "telegram_identity_conflict",
    "Source listing ID was reused inconsistently": "source_listing_identity_conflict",
    "Conflicting historical observation; refusing overwrite": "historical_observation_conflict",
}


async def collect_once(adapter: MarketAdapter, sessions, settings: Settings) -> str:
    started = time.monotonic()
    async with sessions.begin() as session:
        run = CollectorRun(source=adapter.source)
        session.add(run)
        await session.flush()
        run_id = run.id
    status, error_code = "success", None
    totals = {"seen": 0, "created": 0, "updated": 0}
    stage, current_collection = "healthcheck", None
    try:
        state = await adapter.healthcheck()
        if state != "ok":
            status = state if state in {"disabled", "unavailable"} else "unavailable"
        else:
            stage = "catalogue"
            collections = await adapter.get_collections()
            async with sessions.begin() as session:
                await put_catalogue(session, adapter.source, collections)
                await put_collection_mappings(
                    session, adapter.source, settings.market_scopes(adapter.source)
                )
            for collection_id in settings.collection_ids(adapter.source):
                current_collection, stage = collection_id, "read_listings"
                batch = await adapter.get_listings(collection_id)
                stage = "persist_listings"
                rejected = 0
                while True:
                    try:
                        async with sessions.begin() as session:
                            counts = await persist_batch(session, batch, run_id)
                        break
                    except TelegramIdentityConflict as exc:
                        # The transaction has rolled back. Reject every currency
                        # observation for this native gift, never reconcile/overwrite
                        # identities automatically, then retry the remaining batch.
                        bad = [
                            q
                            for q in batch.listings
                            if q.identity.source_gift_id == exc.source_gift_id
                        ]
                        if not bad:
                            raise
                        rejected += len(bad)
                        async with sessions.begin() as session:
                            session.add(
                                SystemEvent(
                                    source=adapter.source,
                                    kind="collector_identity_rejection",
                                    observed_at=batch.observed_at,
                                    details={
                                        **exc.details,
                                        "run_id": str(run_id),
                                        "rejected_observations": len(bad),
                                    },
                                )
                            )
                        batch = batch.model_copy(
                            update={
                                "listings": tuple(
                                    q
                                    for q in batch.listings
                                    if q.identity.source_gift_id != exc.source_gift_id
                                ),
                                "complete": False,
                                "quality": {
                                    **batch.quality,
                                    "error_code": "telegram_identity_conflict",
                                    "rejected_identity_observations": rejected,
                                },
                            }
                        )
                for key in totals:
                    totals[key] += counts[key]
                if not batch.complete:
                    status = "partial"
                    if error_code != "telegram_identity_conflict":
                        error_code = str(batch.quality.get("error_code", "incomplete_scan"))
    except SourceUnavailable as exc:
        status, error_code = "unavailable", getattr(exc, "code", "source_unavailable")
    except asyncio.CancelledError:
        status, error_code = "cancelled", "CancelledError"
        raise
    except Exception as exc:
        # Never log exception messages, payloads, auth data or connection strings.
        status, error_code = "failed", type(exc).__name__
        if type(exc) is ValueError and len(exc.args) == 1 and isinstance(exc.args[0], str):
            error_code = VALUE_ERROR_CODES.get(exc.args[0], "ValueError")
    finally:
        async with sessions.begin() as session:
            record = await session.scalar(select(CollectorRun).where(CollectorRun.id == run_id))
            record.status = status
            record.ended_at = utcnow()
            record.records_seen = totals["seen"]
            record.records_created = totals["created"]
            record.records_updated = totals["updated"]
            record.latency_ms = int((time.monotonic() - started) * 1000)
            record.error_code = error_code
            if error_code:
                session.add(
                    SystemEvent(
                        observed_at=utcnow(),
                        source=adapter.source,
                        kind="collector_error",
                        details={
                            "code": error_code,
                            "stage": stage,
                            "collection_id": current_collection,
                        },
                    )
                )
        log.info(
            "collector_run", source=adapter.source, status=status, **totals, error_code=error_code
        )
    return status


async def run_collector(adapter: MarketAdapter, sessions, settings: Settings):
    while True:
        try:
            await collect_once(adapter, sessions, settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error(
                "collector_storage_unavailable",
                source=adapter.source,
                error_code=type(exc).__name__,
            )
        await asyncio.sleep(settings.collect_interval_seconds)
