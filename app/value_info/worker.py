"""Bounded enrichment using the existing adapter and its serialized read-only RPCs."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import structlog
from sqlalchemy import select, text, update

from app.adapters.base import SourceUnavailable
from app.adapters.telegram import TelegramAdapter
from app.config import Settings
from app.domain import utcnow
from app.models import SystemEvent, ValueInfoRun
from app.repository import persist_cooldown, source_cooldown_until
from app.value_info.diagnostics import failure_metadata
from app.value_info.priority import watch_targets
from app.value_info.repository import (
    hourly_budget_used,
    persist_owner_observation,
    persist_value_info,
    reserve_rpc,
)
from app.value_info.state import WatchState

LOCK_KEY = 719304251
log = structlog.get_logger()


@asynccontextmanager
async def ownership(engine):
    # Keep exclusive ownership across RPC waits without pinning an MVCC snapshot.
    async with engine.connect() as guard:
        guard = await guard.execution_options(isolation_level="AUTOCOMMIT")
        acquired = await guard.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY})
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    await guard.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
                except BaseException:
                    # Never return a pooled physical connection still owning the lock.
                    await guard.invalidate()
                    raise


async def enrichment_once(adapter: TelegramAdapter, sessions, engine, settings: Settings) -> str:
    if (
        not settings.collectors_enabled
        or not settings.telegram_value_info_enabled
        or not settings.telegram_configured
    ):
        return "disabled"
    async with ownership(engine) as acquired:
        if not acquired:
            return "already_running"
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL statement_timeout='30000ms'"))
            await session.execute(text("SET LOCAL work_mem='64MB'"))
            # Only this lock holder may declare a prior process interrupted.
            await session.execute(
                update(ValueInfoRun)
                .where(ValueInfoRun.status == "running")
                .values(
                    status="interrupted",
                    ended_at=utcnow(),
                    error_code="worker_interrupted",
                )
            )
            latest = await session.scalar(
                select(ValueInfoRun).order_by(ValueInfoRun.started_at.desc()).limit(1)
            )
            if latest and utcnow() < latest.started_at + timedelta(
                seconds=settings.telegram_value_info_watch_seconds
            ):
                return "not_due"
            cooldown = await source_cooldown_until(session, "telegram")
            if cooldown and cooldown > utcnow():
                return "cooldown"
            remaining = settings.telegram_value_info_hourly_rpc_budget - await hourly_budget_used(
                session, utcnow()
            )
            if remaining < 2:
                return "budget_exhausted"
            selected = await watch_targets(
                session,
                utcnow(),
                min(settings.telegram_value_info_batch_size, remaining // 2),
                settings.telegram_value_info_bootstrap_candidates,
                settings=settings,
            )
            if latest is None and settings.telegram_value_info_initial_repeat and len(selected) > 1:
                sample = selected[: max(1, len(selected) // 2)]
                selected = sample + sample
            key = uuid4()
            session.add(
                ValueInfoRun(
                    id=key,
                    status="running",
                    attempted=0,
                    saved=0,
                    failed=0,
                    started_at=utcnow(),
                    heartbeat_at=utcnow(),
                )
            )
        saved, failed, attempted, last_error = 0, 0, 0, None
        try:
            for target in selected:
                attempted += 1
                error = None
                parse_stage = None
                diagnostic = {}
                owner_succeeded = value_succeeded = False
                async with sessions() as session:
                    prior_state = await session.get(WatchState, target.gift_id)
                    prior_details = dict(prior_state.details) if prior_state else {}
                    prior_failure = await session.scalar(
                        select(SystemEvent.id)
                        .where(
                            SystemEvent.kind == "value_info_target_failure",
                            SystemEvent.details["gift_id"].as_string() == str(target.gift_id),
                            SystemEvent.observed_at <= utcnow(),
                            SystemEvent.ingested_at <= utcnow(),
                        )
                        .limit(1)
                    )

                async def before_identity(selected_target=target):
                    async with sessions.begin() as session:
                        await reserve_rpc(
                            session,
                            selected_target,
                            key,
                            "payments.getUniqueStarGift",
                            settings.telegram_value_info_hourly_rpc_budget,
                        )

                async def before_value(selected_target=target):
                    async with sessions.begin() as session:
                        await reserve_rpc(
                            session,
                            selected_target,
                            key,
                            "payments.getUniqueStarGiftValueInfo",
                            settings.telegram_value_info_hourly_rpc_budget,
                        )

                try:
                    identity = await adapter.get_owner_observation(
                        target, before_invoke=before_identity
                    )
                    owner_succeeded = True
                    async with sessions.begin() as session:
                        await persist_owner_observation(session, target, identity)
                    value = await adapter.get_value_info(
                        target.telegram_slug, before_invoke=before_value
                    )
                    value_succeeded = True
                    async with sessions.begin() as session:
                        saved += int(await persist_value_info(session, target, value, key))
                except SourceUnavailable as exc:
                    diagnostic = failure_metadata(
                        exc, owner_succeeded=owner_succeeded, value_succeeded=value_succeeded
                    )
                    parse_stage = getattr(exc, "parse_stage", None)
                    if parse_stage not in {
                        "identity",
                        "owner",
                        "attributes",
                        "native_asks",
                        "canonical",
                    }:
                        parse_stage = None
                    failed += 1
                    error = (
                        "budget_exhausted"
                        if str(exc) == "Value info hourly budget exhausted"
                        else "malformed_provider_response"
                        if str(exc)
                        in {
                            "Malformed Telegram value info",
                            "Malformed Telegram unique gift evidence",
                        }
                        else "provider_read_unavailable"
                    )
                except Exception:
                    failed += 1
                    error = "provider_record_unavailable"
                    diagnostic = {
                        "parser_stage": "pre_parser",
                        "error_category": "temporary_unavailable",
                        "retryable": True,
                        "owner_succeeded": owner_succeeded,
                        "value_succeeded": value_succeeded,
                    }
                if error is not None:
                    last_error = error
                async with sessions.begin() as session:
                    if error in {
                        "provider_read_unavailable",
                        "malformed_provider_response",
                        "provider_record_unavailable",
                    }:
                        now = utcnow()
                        session.add(
                            SystemEvent(
                                kind="value_info_target_failure",
                                source="telegram",
                                observed_at=now,
                                ingested_at=now,
                                details={
                                    "gift_id": str(target.gift_id),
                                    "run_id": str(key),
                                    "error_code": error,
                                    "parse_stage": parse_stage,
                                    **diagnostic,
                                    "collection_id": target.collection_id,
                                    "attempt_timestamp": now.isoformat(),
                                    "poll_lane": prior_details.get(
                                        "poll_lane", "historical_unknown"
                                    ),
                                    "failed_previously": prior_failure is not None,
                                },
                            )
                        )
                    await session.execute(
                        update(ValueInfoRun)
                        .where(ValueInfoRun.id == key)
                        .values(
                            attempted=attempted,
                            saved=saved,
                            failed=failed,
                            heartbeat_at=utcnow(),
                            error_code=last_error,
                        )
                    )
                    await persist_cooldown(session, "telegram", adapter.cooldown_remaining_seconds)
                    from app.value_info.state import record_result

                    await record_result(session, target.gift_id, key, utcnow(), error, settings)
                if adapter.cooldown_remaining_seconds > 0 or error == "budget_exhausted":
                    break
                await asyncio.sleep(settings.telegram_value_info_request_gap_seconds)
            outcome = (
                "budget_exhausted"
                if last_error == "budget_exhausted"
                else "partial"
                if failed
                else ("ok" if saved else "no_verified_targets")
            )
            async with sessions.begin() as session:
                await session.execute(
                    update(ValueInfoRun)
                    .where(ValueInfoRun.id == key)
                    .values(
                        status=outcome,
                        ended_at=utcnow(),
                        heartbeat_at=utcnow(),
                    )
                )
            return outcome
        except asyncio.CancelledError:
            raise
        # If storage fails/crashes, the next lock holder recovers the operational run.


async def run_value_info_enrichment(adapter: TelegramAdapter, sessions, engine, settings: Settings):
    while True:
        try:
            outcome = await enrichment_once(adapter, sessions, engine, settings)
            if outcome == "disabled":
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            log.error("value_info_enrichment_unavailable", error_code="storage_unavailable")
        await asyncio.sleep(30)
