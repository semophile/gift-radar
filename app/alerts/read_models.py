"""Precomputed, bounded private read models. Commands never run market analytics."""

import asyncio
from collections import Counter
from datetime import timedelta
from statistics import median
from uuid import UUID

import httpx
from sqlalchemy import func, select, text

from app.alerts.policy import number
from app.alerts.repository import (
    DELIVERY,
    ELIGIBLE_SQL,
    OUTCOME,
    SOURCE,
    SUPPRESS,
    checkpoint,
    get_intent,
    save,
)
from app.domain import utcnow
from app.flip.storage import FlipArtifact
from app.models import MarketplaceCheckpoint, SystemEvent

CORE_GETS = {
    "health": "http://127.0.0.1:8000/health",
    "learning": "http://127.0.0.1:8001/learning/status",
    "flip": "http://127.0.0.1:8001/flip/status",
    "tonapi": "http://127.0.0.1:8001/tonapi/status",
}


def forward_performance(alerts, outcomes, at, horizons, partial=False):
    """alerts contains only acknowledged sends of real forward alerts, never TEST."""
    sent = {a["id"]: a for a in alerts}
    grouped: dict[str, list] = {}
    for o in outcomes:
        root = o.get("root_alert_id")
        if root in sent:
            grouped.setdefault(root, []).append(o["outcome"])
    result = {
        "alerts": len(sent),
        "watch": 0,
        "strong": 0,
        "matured": 0,
        "pending": 0,
        "censored": 0,
        "provider_sold": 0,
        "transfers": 0,
        "executions": 0,
        "verified_execution_prices": 0,
        "price_up": 0,
        "price_down": 0,
        "median_ask_change": None,
        "by_reason": {},
        "partial": partial,
        "sample_limit": 200,
        "basis": "actually_sent_forward_alerts_only",
        "paper_pnl": "unavailable",
        "as_of": at.isoformat(),
    }
    changes = []
    for root, a in sent.items():
        snapshot = a["snapshot"]
        decision = snapshot.get("opportunity", {})
        result["strong" if decision.get("decision") == "STRONG_WATCH" else "watch"] += 1
        records = grouped.get(root, [])
        completed = {h for o in records for h in o.get("matured_horizons", [])}
        result["matured"] += len(completed)
        result["pending"] += len(horizons) - len(completed)
        result["censored"] += sum(
            len(o.get("matured_horizons", []))
            for o in records
            if o.get("observation_status") == "CENSORED_UNKNOWN"
        )
        for name, key in (
            ("provider_sold", "provider_sold"),
            ("transfers", "transfer"),
            ("executions", "execution"),
            ("verified_execution_prices", "execution_price"),
        ):
            result[name] += int(any(o.get(key) for o in records))
        latest = max(records, key=lambda o: o["as_of"]) if records else {}
        change = number(latest.get("ask_change_fraction"))
        if change is not None:
            changes.append(change)
            result["price_up"] += int(change > 0)
            result["price_down"] += int(change < 0)
        for code in set(decision.get("reasons", []) or ["NO_RECORDED_REASON_CODES"]):
            reason = result["by_reason"].setdefault(
                code, {"sample": 0, "matured": 0, "evidence_available": 0}
            )
            reason["sample"] += 1
            reason["matured"] += int(bool(completed))
            reason["evidence_available"] += int(any(o.get("evidence") for o in records))
    if changes:
        result["median_ask_change"] = str(median(changes))
    return result


async def performance(session, cfg, at):
    rows = (
        await session.scalars(
            select(SystemEvent)
            .where(
                SystemEvent.source == SOURCE,
                SystemEvent.kind == DELIVERY,
                SystemEvent.details["chat_ref"].as_string() == cfg.chat_ref,
                SystemEvent.details["delivery_status"].as_string() == "SENT",
                SystemEvent.details["category"].as_string() == "ALERT",
                SystemEvent.observed_at <= at,
                SystemEvent.ingested_at <= at,
            )
            .order_by(SystemEvent.ingested_at.desc())
            .limit(201)
        )
    ).all()
    alerts = []
    for row in rows[:200]:
        root = await get_intent(session, UUID(row.details["root_alert_id"]), cfg.chat_ref)
        if root:
            alerts.append(
                {
                    "id": str(root.id),
                    "snapshot": root.details["snapshot"],
                    "sent_at": row.details["sent_at"],
                }
            )
    ids = [a["id"] for a in alerts]
    outcomes = (
        (
            await session.scalars(
                select(SystemEvent)
                .where(
                    SystemEvent.source == SOURCE,
                    SystemEvent.kind == OUTCOME,
                    SystemEvent.details["chat_ref"].as_string() == cfg.chat_ref,
                    SystemEvent.details["root_alert_id"].as_string().in_(ids),
                    SystemEvent.observed_at <= at,
                    SystemEvent.ingested_at <= at,
                )
                .order_by(SystemEvent.ingested_at.desc())
                .limit(2001)
            )
        ).all()
        if ids
        else []
    )
    return forward_performance(
        alerts,
        [o.details for o in outcomes[:2000]],
        at,
        cfg.policy().horizons,
        len(rows) > 200 or len(outcomes) > 2000,
    )


async def refresh(sessions, cfg, *, force=False):
    async with sessions() as s:
        state = await checkpoint(s, "state:" + cfg.chat_ref)
    at = utcnow()
    if not force and at.timestamp() - state.get("refreshed_epoch", 0) < 60:
        return

    async def fetch(client, name, url):
        try:
            response = await client.get(url)
            body = response.json() if response.status_code == 200 else {}
            if not isinstance(body, dict):
                return name, {}
            # Explicit fields only; never forward a private/raw response to the bot ledger.
            if name == "health":
                return name, {"status": body.get("status")}
            if name == "learning":
                return name, {
                    "state": body.get("state"),
                    "last_completed": body.get("last_completed"),
                }
            if name == "flip":
                cycle = body.get("cycle") or {}
                return name, {"status": body.get("status"), "cycle": {"at": cycle.get("at")}}
            return name, {"status": body.get("status"), "mode": "shadow"}
        except (httpx.HTTPError, ValueError):
            return name, {}

    async with httpx.AsyncClient(timeout=2, trust_env=False, follow_redirects=False) as client:
        core = dict(await asyncio.gather(*(fetch(client, k, v) for k, v in CORE_GETS.items())))
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='3000ms'"))
        day = at.replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = at - timedelta(hours=24)
        # Only suppressed count is displayed. Do not scan/group unrelated bot
        # event payloads (polling, callbacks, delivery diagnostics) for this metric.
        suppressed = await s.scalar(
            select(func.count())
            .select_from(SystemEvent)
            .where(
                SystemEvent.source == SOURCE,
                SystemEvent.kind == SUPPRESS,
                SystemEvent.details["chat_ref"].as_string() == cfg.chat_ref,
                SystemEvent.ingested_at >= day,
                SystemEvent.ingested_at <= at,
            )
        )
        deliveries = (
            await s.scalars(
                select(SystemEvent)
                .where(
                    SystemEvent.source == SOURCE,
                    SystemEvent.kind == DELIVERY,
                    SystemEvent.details["chat_ref"].as_string() == cfg.chat_ref,
                    SystemEvent.ingested_at >= cutoff,
                    SystemEvent.ingested_at <= at,
                )
                .order_by(SystemEvent.ingested_at.desc())
                .limit(2001)
            )
        ).all()
        stats: Counter[str] = Counter()
        last_alert = None
        for row in deliveries[:2000]:
            d = row.details
            if d.get("delivery_status") == "SENT" and d.get("category") == "ALERT":
                stats["sent_24h"] += 1
                stats["sent_today"] += int(row.ingested_at >= day)
                last_alert = last_alert or d.get("sent_at")
            if d.get("delivery_status") in ("FAILED", "BLOCKED", "UNKNOWN"):
                stats["delivery_failures"] += 1
        # Count all decisions without detoasting their large JSON payloads.
        total_decisions = await s.scalar(
            select(func.count())
            .select_from(FlipArtifact)
            .where(
                FlipArtifact.kind == "decision",
                FlipArtifact.ingested_at >= day,
                FlipArtifact.ingested_at <= at,
            )
        )
        decision_rows = (
            await s.execute(
                select(FlipArtifact.payload["opportunity"]["decision"].as_string(), func.count())
                .where(
                    text(ELIGIBLE_SQL),
                    FlipArtifact.ingested_at >= day,
                    FlipArtifact.ingested_at <= at,
                )
                # Repeated JSON paths otherwise get independent asyncpg bind slots;
                # PostgreSQL then cannot prove the GROUP BY expression is identical.
                .group_by(text("1"))
            )
        ).all()
        decisions = dict(decision_rows)
        pending = await s.scalar(
            select(func.count())
            .select_from(MarketplaceCheckpoint)
            .where(
                MarketplaceCheckpoint.source == SOURCE,
                MarketplaceCheckpoint.scope.like("track:" + cfg.chat_ref + ":%"),
                MarketplaceCheckpoint.state["phase"].as_string() == "ACTIVE",
            )
        )
        perf = await performance(s, cfg, at)
        state.update(
            status="ONLINE",
            error=None,
            error_stage=None,
            error_code=None,
            error_sqlstate=None,
            core=core,
            refreshed_at=at.isoformat(),
            refreshed_epoch=at.timestamp(),
            last_alert=last_alert,
            pending_outcomes=pending,
            sent_today=stats["sent_today"],
            sent_24h=stats["sent_24h"],
            delivery_failures=stats["delivery_failures"],
            suppressed_today=suppressed or 0,
            decisions_today=total_decisions,
            watch_today=decisions.get("WATCH", 0),
            strong_today=decisions.get("STRONG_WATCH", 0),
            performance=perf,
            notification_policy=cfg.policy().model_dump(mode="json"),
            bounded=True,
            delivery_counts_partial=len(deliveries) > 2000,
            count_day_timezone="UTC",
        )
        await save(s, "state:" + cfg.chat_ref, state)
