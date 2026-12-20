"""Independent public-source research history; no canonical listing or sale promotion."""

import asyncio
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.adapters.fragment import FragmentResearchProbe
from app.config import Settings
from app.domain import utcnow
from app.models import SaleResearchArtifact, SystemEvent

LOCK = 719304290
ATTEMPT = "fragment_research_attempt"
OBSERVATION = "fragment_research_observation"


async def observe_once(probe, sessions, engine, cfg: Settings) -> str:
    if not cfg.collectors_enabled or not cfg.fragment_research_enabled:
        return "disabled"
    async with engine.begin() as guard:
        if not await guard.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK}):
            return "already_running"
        now = utcnow()
        async with sessions.begin() as session:
            prior = await session.scalar(
                select(SystemEvent)
                .where(SystemEvent.kind == ATTEMPT, SystemEvent.source == "fragment")
                .order_by(SystemEvent.observed_at.desc())
                .limit(1)
            )
            if prior and now < prior.observed_at + timedelta(
                seconds=cfg.fragment_research_interval_seconds
            ):
                return "not_due"
            bucket = int(now.timestamp()) // cfg.fragment_research_interval_seconds
            key = uuid5(NAMESPACE_URL, f"gift-radar:fragment-research:{bucket}")
            reserved = await session.scalar(
                insert(SystemEvent)
                .values(
                    id=key,
                    kind=ATTEMPT,
                    source="fragment",
                    observed_at=now,
                    ingested_at=now,
                    details={"maximum_public_gets": 4, "bucket": bucket},
                )
                .on_conflict_do_nothing(index_elements=["id"])
                .returning(SystemEvent.id)
            )
            if reserved is None:
                return "not_due"
        observation = await probe.observe()
        payload = observation.safe_dict()
        payload.update(
            learning_labels_enabled=False, canonical_ingestion_enabled=False, real_execution=False
        )
        async with sessions.begin() as session:
            await session.execute(
                insert(SystemEvent)
                .values(
                    id=uuid5(NAMESPACE_URL, f"gift-radar:fragment-result:{key}"),
                    kind=OBSERVATION,
                    source="fragment",
                    observed_at=observation.observed_at,
                    ingested_at=utcnow(),
                    details=payload,
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )
        return observation.status


async def run_observer(sessions, engine, cfg: Settings):
    probe = FragmentResearchProbe(interval_seconds=cfg.fragment_research_interval_seconds)
    try:
        while True:
            try:
                state = await observe_once(probe, sessions, engine, cfg)
                if state == "disabled":
                    return
                if state in {"BLOCKED", "NETWORK_ERROR", "INVALID_RESPONSE"}:
                    async with sessions.begin() as session:
                        now = utcnow()
                        session.add(
                            SystemEvent(
                                kind="fragment_read_error",
                                source="fragment",
                                observed_at=now,
                                ingested_at=now,
                                details={"error_code": state, "scope": "public_catalog"},
                            )
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                try:
                    async with sessions.begin() as session:
                        now = utcnow()
                        session.add(
                            SystemEvent(
                                kind="fragment_read_error",
                                source="fragment",
                                observed_at=now,
                                ingested_at=now,
                                details={
                                    "error_code": "FRAGMENT_STORAGE_OR_READ_FAILED",
                                    "scope": "public_catalog",
                                },
                            )
                        )
                except Exception:
                    pass  # A DB outage cannot terminate this independent retry loop.
            await asyncio.sleep(60)
    finally:
        await probe.close()


async def history(session, at: datetime, limit: int = 1000) -> tuple[list, bool]:
    rows = (
        await session.scalars(
            select(SystemEvent)
            .where(
                SystemEvent.source == "fragment",
                SystemEvent.kind == OBSERVATION,
                SystemEvent.observed_at <= at,
                SystemEvent.ingested_at <= at,
            )
            .order_by(SystemEvent.observed_at.desc())
            .limit(limit + 1)
        )
    ).all()
    return list(rows[:limit]), len(rows) > limit


def summary(rows, at: datetime, cfg: Settings, truncated: bool) -> dict:
    latest = rows[0] if rows else None
    claims: dict[tuple[str, str], dict] = {}
    for row in reversed(rows):
        for claim in row.details.get("historical_claims", []):
            # A price revision or another poll does not create another event.
            if claim.get("event_at"):
                claims.setdefault((claim["source_subject"], claim["event_at"]), claim)
    age = (at - latest.observed_at).total_seconds() if latest else None
    return {
        "as_of": at,
        "enabled": cfg.fragment_research_enabled and cfg.collectors_enabled,
        "status": latest.details.get("status") if latest else "NOT_STARTED",
        "latest_observed_at": latest.observed_at if latest else None,
        "data_age_seconds": age,
        "stale": age is None or age > cfg.fragment_research_interval_seconds * 2,
        "interval_seconds": cfg.fragment_research_interval_seconds,
        "public_observations": len(rows),
        "observation_history_truncated": truncated,
        "reported_historical_claims": len(claims),
        "source_quote_proxies": len(latest.details.get("source_quote_proxies", []))
        if latest
        else 0,
        "verified_mappings": 0,
        "confirmed_executions": 0,
        "learning_labels_enabled": False,
        "canonical_ingestion_enabled": False,
        "trading_enabled": False,
        "complete": False,
        "limitations": [
            "public_reported_prices_not_transaction_receipts",
            "gift_paths_not_verified_telegram_identity",
            "transfers_not_sales",
            "partial_catalog_coverage",
        ],
    }


def router(sessions, cfg: Settings) -> APIRouter:
    routes = APIRouter(prefix="/fragment", tags=["read-only public source observations"])

    async def read(as_of, detailed):
        at = as_of or utcnow()
        if at > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        try:
            async with asyncio.timeout(10), sessions.begin() as session:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                rows, truncated = await history(session, at)
                proxy = await session.scalar(
                    select(SaleResearchArtifact)
                    .where(
                        SaleResearchArtifact.scope == "fragment:TON:ask-proxy",
                        SaleResearchArtifact.observed_at <= at,
                        SaleResearchArtifact.ingested_at <= at,
                    )
                    .order_by(SaleResearchArtifact.observed_at.desc())
                    .limit(1)
                )
            result = summary(rows, at, cfg, truncated)
            result["source_proxy_research"] = {
                "status": proxy.status if proxy else "NOT_STARTED",
                "last_audit_at": proxy.observed_at if proxy else None,
                "quote_count": proxy.payload.get("quote_count", 0) if proxy else 0,
                "target": "future_same_fragment_source_subject_ask_proxy",
                "canonical_identity_verified": False,
                "sale_probability": None,
                "model_deployed": False,
            }
            if detailed:
                claims: dict[tuple[str, str], dict] = {}
                for row in reversed(rows):
                    for claim in row.details.get("historical_claims", []):
                        if claim.get("event_at"):
                            claims.setdefault(
                                (claim["source_subject"], claim["event_at"]),
                                {
                                    **claim,
                                    "first_known_at": row.ingested_at,
                                    "classification": "REPORTED_HISTORICAL_FRAGMENT_CLAIM",
                                    "identity_verified": False,
                                    "learning_label_eligible": False,
                                },
                            )
                result["historical_claims"] = list(claims.values())
                result["latest_source_quote_proxies"] = (
                    rows[0].details.get("source_quote_proxies", []) if rows else []
                )
            return result
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "fragment_research_history_unavailable") from None

    @routes.get("/status")
    async def status(as_of: AwareDatetime | None = None):
        return await read(as_of, False)

    @routes.get("/observations")
    async def observations(as_of: AwareDatetime | None = None):
        return await read(as_of, True)

    return routes
