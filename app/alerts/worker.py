"""Isolated private notification outbox. Never starts or calls marketplace workers."""

import asyncio
import hashlib
import re
from contextlib import suppress
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import Float, cast, select, text

from app.adapters.listing_links import exact_url
from app.alerts import render
from app.alerts.config import AlertSettings
from app.alerts.links import optional_context
from app.alerts.outcomes import checkpoints, observe, semantic_key
from app.alerts.policy import cooldown_result, eligible, number
from app.alerts.repository import (
    COMMAND,
    DELIVERY,
    INTENT,
    OUTCOME,
    SMOKE,
    SOURCE,
    SUPPRESS,
    checkpoint,
    due,
    event,
    get_intent,
    identifier,
    new_decisions,
    queue,
    save,
)
from app.alerts.snapshot import freeze, native
from app.alerts.transport import BotApi, BotResult
from app.domain import utcnow
from app.flip.storage import FlipArtifact
from app.models import MarketplaceCheckpoint

LOCK = 719315601
DECISION_LOCK = 719315602
CALLBACK = re.compile(r"^(why|comp|vis|out|stat):([a-f0-9]{32})$")


async def owns_lease(connection):
    return bool(
        await connection.scalar(
            text(
                "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                "AND pid=pg_backend_pid() AND classid=0 AND objid=:k AND objsubid=1 AND granted)"
            ),
            {"k": LOCK},
        )
    )


def clock(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("alert_naive_clock")
    return result


def valid_decision(row, at):
    try:
        s = row.payload
        cutoff = clock(s["knowledge_cutoff"])
        if native(s):
            age = s.get("freshness_seconds") or s.get("policy", {}).get("analytics", {}).get(
                "stale_after_seconds"
            )
            return (
                row.version == "getgems-liquidity-v1"
                and s.get("market") == "getgems"
                and str(row.id) == s["id"]
                and isinstance(s.get("source_asset_id"), str)
                and bool(s["source_asset_id"])
                and isinstance(s.get("source_collection_id"), str)
                and bool(s["source_collection_id"])
                and s.get("liquidity_decision") in ("LIQUID_WATCH", "HOT_FLOW")
                and s.get("opportunity", {}).get("decision") in ("WATCH", "STRONG_WATCH")
                and number(s.get("ask")) is not None
                and number(s["ask"]) > 0
                and bool(s.get("currency"))
                and bool(exact_url(s.get("listing_url"), "getgems", s["source_asset_id"]))
                and isinstance(age, (int, float))
                and age > 0
                and clock(s["observed_at"]) <= clock(s["ingested_at"]) <= cutoff
                and (at - clock(s["observed_at"])).total_seconds() <= age
                and cutoff <= row.observed_at <= row.ingested_at <= at
            )
        return (
            str(row.id) == s["id"]
            and UUID(s["gift_id"]) == row.gift_id
            and bool(UUID(s["listing_id"]))
            and clock(s["observed_at"]) <= cutoff
            and clock(s["ingested_at"]) <= cutoff
            and cutoff <= row.observed_at <= row.ingested_at <= at
        )
    except (ValueError, KeyError, TypeError):
        return False


async def initialize(sessions, cfg):
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='3000ms'"))
        state = await checkpoint(s, "state:" + cfg.chat_ref)
        state.setdefault("activated_at", utcnow().isoformat())
        mode = "getgems_liquidity" if cfg.getgems_only else "legacy"
        if state.get("product_mode") != mode:
            state.update(product_mode=mode, product_activated_at=utcnow().isoformat())
        state.update(status="STARTING", paper_only=True, private=True)
        await save(s, "state:" + cfg.chat_ref, state)
        # A prior POST may have succeeded. Never resend ambiguous deliveries.
        rows = (
            await s.scalars(
                select(MarketplaceCheckpoint)
                .where(
                    MarketplaceCheckpoint.source == SOURCE,
                    MarketplaceCheckpoint.scope.like("queue:" + cfg.chat_ref + ":%"),
                    MarketplaceCheckpoint.state["phase"].as_string() == "STARTED",
                )
                .limit(100)
            )
        ).all()
        for row in rows:
            state = dict(row.state)
            state.update(phase="UNKNOWN", error="BOT_RESTART_DELIVERY_UNCERTAIN")
            await save(s, row.scope, state)
            await event(
                s,
                DELIVERY,
                identifier(state["intent_id"], "restart-unknown"),
                {**state, "delivery_status": "UNKNOWN"},
            )


async def decisions(sessions, cfg):
    async with sessions.begin() as s:
        if not await s.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": DECISION_LOCK}):
            return 0
        await s.execute(text("SET LOCAL statement_timeout='3000ms'"))
        state = await checkpoint(s, "state:" + cfg.chat_ref)
        at = utcnow()
        rows = await new_decisions(
            s, cfg, clock(state.get("product_activated_at", state["activated_at"])), at
        )
        for row in rows:
            key = identifier(cfg.chat_ref, "decision", row.id)
            base = {"decision_id": str(row.id), "chat_ref": cfg.chat_ref}
            if not eligible(row.payload, cfg.policy()) or not valid_decision(row, at):
                await event(
                    s, SUPPRESS, key, {**base, "reasons": ["UPSTREAM_DECISION_UNAVAILABLE"]}
                )
                continue
            snapshot = await freeze(s, row)
            identity = (
                "getgems:"
                + hashlib.sha256(
                    (snapshot["source_collection_id"] + ":" + snapshot["source_asset_id"]).encode()
                ).hexdigest()
                if native(snapshot)
                else row.gift_id.hex
            )
            scope = f"cooldown:{cfg.chat_ref}:{identity}"
            previous = await checkpoint(s, scope)
            allow, reasons = True, ["FIRST_ELIGIBLE_DECISION_OBSERVED"]
            if previous:
                old = await get_intent(s, UUID(previous["intent_id"]), cfg.chat_ref)
                if old:
                    allow, reasons = cooldown_result(
                        old.details["snapshot"], snapshot, clock(previous["at"]), at, cfg.policy()
                    )
            if not allow:
                await event(
                    s, SUPPRESS, key, {**base, "gift_id": str(row.gift_id), "reasons": reasons}
                )
                continue
            if not native(snapshot):
                snapshot["market_links"] = await optional_context(sessions, snapshot)
            added = await queue(
                s,
                cfg,
                key,
                INTENT,
                {
                    **base,
                    "snapshot": snapshot,
                    "decision_created_at": row.ingested_at.isoformat(),
                    "why_now": reasons,
                    "notification_policy": cfg.policy().model_dump(mode="json"),
                    "message": render.message(snapshot, key, reasons),
                },
                expires=min(
                    at + timedelta(seconds=cfg.policy().cooldown_seconds),
                    clock(snapshot["observed_at"])
                    + timedelta(seconds=snapshot.get("freshness_seconds") or 1),
                ),
            )
            if added:
                await save(s, scope, {"intent_id": str(key), "at": at.isoformat()})
        return len(rows)


async def deliver(sessions, cfg, api):
    async with sessions() as s:
        scopes = [r.scope for r in await due(s, cfg, utcnow())]
    for scope in scopes:
        async with sessions.begin() as s:
            row = await s.scalar(
                select(MarketplaceCheckpoint)
                .where(MarketplaceCheckpoint.source == SOURCE, MarketplaceCheckpoint.scope == scope)
                .with_for_update()
            )
            state = dict(row.state)
            if state["phase"] not in ("PENDING", "RETRY"):
                continue
            if float(state["next_epoch"]) > utcnow().timestamp():
                continue
            intent = await get_intent(s, UUID(state["intent_id"]), cfg.chat_ref)
            if not intent:
                continue
            details = dict(intent.details)
            if (
                cfg.getgems_only
                and details.get("category") == "ALERT"
                and (
                    not native(details.get("snapshot", {}))
                    or not exact_url(
                        details.get("snapshot", {}).get("listing_url"),
                        "getgems",
                        details.get("snapshot", {}).get("source_asset_id"),
                    )
                )
            ):
                state.update(phase="EXPIRED", error="LEGACY_PRODUCT_MODE_PAUSED")
                await save(s, scope, state)
                continue
            if state.get("category") == "FOLLOWUP" and not cfg.flip_alerts_outcome_updates:
                state.update(phase="EXPIRED", error="OUTCOME_DELIVERY_DISABLED")
                await save(s, scope, state)
                continue
            if state.get("expires_at") and clock(state["expires_at"]) < utcnow():
                state.update(phase="EXPIRED", error="NOTIFICATION_EXPIRED_NO_REEVALUATION")
                await save(s, scope, state)
                await event(
                    s,
                    DELIVERY,
                    identifier(intent.id, "expired"),
                    {**state, "delivery_status": "EXPIRED"},
                )
                continue
            budget_scope = "send-budget:" + cfg.chat_ref
            budget = await checkpoint(s, budget_scope)
            starts = [t for t in budget.get("starts", []) if t > utcnow().timestamp() - 3600]
            if (
                state["category"] in ("ALERT", "FOLLOWUP")
                and len(starts) >= cfg.flip_alerts_max_hourly_sends
            ):
                state["next_epoch"] = min(starts) + 3601
                await save(s, scope, state)
                continue
            state.update(phase="STARTED", attempt=state["attempt"] + 1)
            if state["category"] in ("ALERT", "FOLLOWUP"):
                await save(s, budget_scope, {"starts": [*starts, utcnow().timestamp()]})
            await save(s, scope, state)
            await event(
                s,
                DELIVERY,
                identifier(intent.id, state["attempt"], "started"),
                {**state, "delivery_status": "STARTED"},
            )
        # Durable reservation commits before any network IO. No DB lock during HTTP.
        method = "sendPhoto" if details["message"].get("photo") else "sendMessage"
        try:
            result = await api.request(
                method, {"chat_id": cfg.flip_alerts_chat_id, **details["message"]}
            )
        except Exception:
            result = BotResult("UNKNOWN", "BOT_UNEXPECTED_DELIVERY_UNCERTAIN")
        at = utcnow()
        async with sessions.begin() as s:
            if result.status == "OK":
                state.update(
                    phase="SENT", sent_at=at.isoformat(), message_id=result.result["message_id"]
                )
            elif result.status == "RETRY" and state["attempt"] < cfg.flip_alerts_max_attempts:
                state.update(
                    phase="RETRY",
                    next_epoch=at.timestamp()
                    + max(result.retry_after, min(300, 5 * 2 ** (state["attempt"] - 1))),
                )
            else:
                state["phase"] = {"UNKNOWN": "UNKNOWN", "BLOCKED": "BLOCKED"}.get(
                    result.status, "FAILED"
                )
            state["error"] = None if result.status == "OK" else result.code
            await save(s, scope, state)
            await event(
                s,
                DELIVERY,
                identifier(intent.id, state["attempt"], "result"),
                {**state, "delivery_status": state["phase"]},
            )
            if result.status == "OK" and state["category"] == "ALERT":
                await save(
                    s,
                    f"track:{cfg.chat_ref}:{intent.id.hex}",
                    {
                        "root_id": str(intent.id),
                        "sent_at": at.isoformat(),
                        "message_id": state["message_id"],
                        "completed": [],
                        "next_epoch": at.timestamp() + cfg.flip_alerts_poll_seconds,
                        "phase": "ACTIVE",
                    },
                )
            if result.retry_after:
                await save(s, "transport:" + cfg.chat_ref, {"cooldown_until": api.cooldown_until})


async def outcomes(sessions, cfg):
    at = utcnow()
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='3000ms'"))
        rows = (
            await s.scalars(
                select(MarketplaceCheckpoint)
                .where(
                    MarketplaceCheckpoint.source == SOURCE,
                    MarketplaceCheckpoint.scope.like("track:" + cfg.chat_ref + ":%"),
                    MarketplaceCheckpoint.state["phase"].as_string() == "ACTIVE",
                    cast(MarketplaceCheckpoint.state["next_epoch"].as_string(), Float)
                    <= at.timestamp(),
                )
                .order_by(cast(MarketplaceCheckpoint.state["next_epoch"].as_string(), Float))
                .limit(20)
            )
        ).all()
        for row in rows:
            track = dict(row.state)
            root = await get_intent(s, UUID(track["root_id"]), cfg.chat_ref)
            if not root:
                continue
            if cfg.getgems_only and not native(root.details["snapshot"]):
                track.update(phase="PAUSED_PRODUCT_MODE")
                await save(s, row.scope, track)
                continue
            sent_at = clock(track["sent_at"])
            result = await observe(s, root.details["snapshot"], sent_at, at)
            matured = checkpoints(sent_at, at, track["completed"], cfg.policy().horizons)
            for horizon in matured:
                # A missed poll is evaluated at the horizon, never with hindsight at restart.
                horizon_at = sent_at + timedelta(seconds=horizon)
                settled = await observe(s, root.details["snapshot"], sent_at, horizon_at)
                settled.update(matured_horizons=[horizon], horizon_label=f"{horizon // 3600}h")
                key = identifier(root.id, "horizon", horizon)
                details = {
                    "chat_ref": cfg.chat_ref,
                    "root_alert_id": str(root.id),
                    "category": "FOLLOWUP",
                    "outcome": settled,
                }
                if cfg.flip_alerts_outcome_updates:
                    await queue(
                        s,
                        cfg,
                        key,
                        OUTCOME,
                        {
                            **details,
                            "message": {
                                "text": render.outcome(settled),
                                "reply_parameters": {
                                    "message_id": track["message_id"],
                                    "allow_sending_without_reply": True,
                                },
                            },
                        },
                        root=root.id,
                        category="FOLLOWUP",
                    )
                else:
                    await event(s, OUTCOME, key, details)
            semantic = semantic_key(result)
            # Persist changed observations separately, including unknown. Never rewrite alerts.
            changed = semantic != track.get("semantic")
            if changed:
                key = identifier(
                    root.id, "outcome", track.get("latest_outcome_id", "initial"), semantic
                )
                result["matured_horizons"] = []
                result["horizon_label"] = "event"
                old = track.get("latest", {})
                meaningful = any(
                    result[k] and not old.get(k)
                    for k in (
                        "provider_sold",
                        "official_sale_report",
                        "owner_changed",
                        "transfer",
                        "execution",
                    )
                )
                meaningful |= (
                    result["listing_status"] == "missing_unconfirmed"
                    and old.get("listing_status") != "missing_unconfirmed"
                )
                before, after = (
                    number(old.get("ask_after", result["ask_before"])),
                    number(result["ask_after"]),
                )
                meaningful |= bool(
                    before
                    and after is not None
                    and abs(after - before) / before >= cfg.policy().material_price_fraction
                )
                details = {
                    "chat_ref": cfg.chat_ref,
                    "root_alert_id": str(root.id),
                    "category": "FOLLOWUP",
                    "outcome": result,
                }
                if cfg.flip_alerts_outcome_updates and meaningful:
                    await queue(
                        s,
                        cfg,
                        key,
                        OUTCOME,
                        {
                            **details,
                            "message": {
                                "text": render.outcome(result),
                                "reply_parameters": {
                                    "message_id": track["message_id"],
                                    "allow_sending_without_reply": True,
                                },
                            },
                        },
                        root=root.id,
                        category="FOLLOWUP",
                    )
                else:
                    await event(s, OUTCOME, key, details)
                track.update(semantic=semantic, latest=result, latest_outcome_id=str(key))
            track["completed"] = sorted(set(track["completed"]) | set(matured))
            track["next_epoch"] = at.timestamp() + 300
            if len(track["completed"]) == len(cfg.policy().horizons):
                track["phase"] = "COMPLETED"
            await save(s, row.scope, track)


async def handle_update(sessions, cfg, api, update):
    update_id = update.get("update_id")
    if type(update_id) is not int:
        return
    message = update.get("message")
    callback = update.get("callback_query")
    body = callback.get("message", {}) if isinstance(callback, dict) else message
    sender = (
        callback.get("from", {}) if isinstance(callback, dict) else (body or {}).get("from", {})
    )
    chat = (body or {}).get("chat", {})
    allowed = (
        chat.get("type") == "private"
        and chat.get("id") == cfg.flip_alerts_chat_id
        and sender.get("id") == cfg.flip_alerts_chat_id
    )
    async with sessions.begin() as s:
        if allowed:
            key = identifier(cfg.chat_ref, "update", update_id)
            state = await checkpoint(s, "state:" + cfg.chat_ref)
            output = None
            photo = None
            action_code = "command"
            if isinstance(callback, dict):
                match = CALLBACK.fullmatch(str(callback.get("data", "")))
                root = await get_intent(s, UUID(match[2]), cfg.chat_ref) if match else None
                if match and root and root.kind in (INTENT, SMOKE):
                    action, snapshot = match[1], root.details["snapshot"]
                    action_code = action
                    if action == "why":
                        output = render.why(snapshot)
                    elif action == "comp":
                        output = render.comparables(snapshot)
                    elif action == "vis":
                        output = render.visual(snapshot)
                        photo = snapshot.get("visual_context", {}).get("image_url")
                    elif action == "stat":
                        output = render.status(state)
                    else:
                        track = await checkpoint(s, f"track:{cfg.chat_ref}:{root.id.hex}")
                        output = render.outcome(track.get("latest", {}))
                else:
                    output = "Эта кнопка недоступна. Состояние радара: /status"
                if match and root:
                    click_scope = (
                        "click:"
                        + cfg.chat_ref
                        + ":"
                        + hashlib.sha256(callback["data"].encode()).hexdigest()[:32]
                    )
                    click_lock = int.from_bytes(
                        hashlib.sha256(click_scope.encode()).digest()[:8], signed=True
                    )
                    await s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": click_lock})
                    previous = await checkpoint(s, click_scope)
                    now = utcnow().timestamp()
                    if now - previous.get("at", 0) < 3:
                        output = None
                    else:
                        await save(s, click_scope, {"at": now})
            else:
                incoming = str((body or {}).get("text", "")).strip().split(maxsplit=1)
                command = (incoming[0] if incoming else "").split("@", 1)[0]
                if command in ("/start", "/help"):
                    output = render.ONBOARDING
                elif command == "/status":
                    output = render.status(state)
                elif command == "/performance":
                    output = render.performance(state.get("performance", {}))
                elif command == "/debug":
                    output = render.debug(state)
                elif command == "/debugdecision":
                    row = None
                    try:
                        row = (
                            await s.get(FlipArtifact, UUID(incoming[1]))
                            if len(incoming) > 1
                            else None
                        )
                    except ValueError:
                        pass
                    output = (
                        render.debug(row.payload)
                        if row
                        and row.kind == "decision"
                        and max(row.observed_at, row.ingested_at) <= utcnow()
                        else "Укажи существующий ID: /debugdecision <id>"
                    )
                elif command == "/testalert":
                    row = await s.scalar(
                        select(FlipArtifact)
                        .where(
                            FlipArtifact.kind == "decision",
                            FlipArtifact.gift_id.is_not(None),
                            FlipArtifact.ingested_at <= utcnow(),
                        )
                        .order_by(FlipArtifact.ingested_at.desc())
                        .limit(1)
                    )
                    snapshot = await freeze(s, row) if row else {}
                    await queue(
                        s,
                        cfg,
                        key,
                        SMOKE,
                        {
                            "test": True,
                            "snapshot": snapshot,
                            "action": "explicit_test",
                            "message": render.message(snapshot, key, test=True),
                        },
                        category="TEST",
                    )
                if command == "/start":
                    blocked = (
                        await s.scalars(
                            select(MarketplaceCheckpoint)
                            .where(
                                MarketplaceCheckpoint.source == SOURCE,
                                MarketplaceCheckpoint.scope.like("queue:" + cfg.chat_ref + ":%"),
                                MarketplaceCheckpoint.state["error"].as_string()
                                == "BOT_CHAT_NOT_READY",
                                MarketplaceCheckpoint.state["phase"].as_string() == "BLOCKED",
                                MarketplaceCheckpoint.state["category"].as_string() != "TEST",
                            )
                            .limit(20)
                        )
                    ).all()
                    for row in blocked:
                        q = dict(row.state)
                        q.update(phase="RETRY", next_epoch=0)
                        await save(s, row.scope, q)
            if output:
                message_payload = {"photo": photo, "caption": output} if photo else {"text": output}
                await queue(
                    s,
                    cfg,
                    key,
                    COMMAND,
                    {
                        "message": message_payload,
                        "action": action_code,
                    },
                    category="COMMAND",
                    expires=utcnow() + timedelta(minutes=15),
                )
        cursor = await checkpoint(s, "poll:" + cfg.chat_ref)
        await save(
            s, "poll:" + cfg.chat_ref, {"offset": max(cursor.get("offset", 0), update_id + 1)}
        )
    if allowed and isinstance(callback, dict) and isinstance(callback.get("id"), str):
        await api.request(
            "answerCallbackQuery", {"callback_query_id": callback["id"], "text": "Готово"}
        )


async def poll(sessions, cfg, api):
    while True:
        try:
            async with sessions() as s:
                cursor = await checkpoint(s, "poll:" + cfg.chat_ref)
            result = await api.request(
                "getUpdates",
                {
                    "offset": cursor.get("offset", 0),
                    "limit": 50,
                    "timeout": 20,
                    "allowed_updates": ["message", "callback_query"],
                },
            )
            if result.status == "OK" and isinstance(result.result, list):
                for update in result.result[:50]:
                    if isinstance(update, dict):
                        await handle_update(sessions, cfg, api, update)
            else:
                async with sessions.begin() as s:
                    await save(
                        s,
                        "poll-health:" + cfg.chat_ref,
                        {"status": result.code, "observed_at": utcnow().isoformat()},
                    )
                await asyncio.sleep(max(5, result.retry_after))
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never interpolate exceptions: HTTP URLs contain the bot credential.
            await asyncio.sleep(10)


async def run(engine, sessions, cfg: AlertSettings):
    if not cfg.flip_alerts_enabled or not cfg.configured:
        return
    api = BotApi(cfg)
    try:
        async with engine.connect() as guard:
            task = None
            try:
                if not await guard.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK}):
                    return
                await guard.commit()
                await initialize(sessions, cfg)
                async with sessions() as s:
                    transport = await checkpoint(s, "transport:" + cfg.chat_ref)
                api.cooldown_until = transport.get("cooldown_until", 0)
                task = asyncio.create_task(poll(sessions, cfg, api), name="private_bot_updates")
                from app.alerts.read_models import refresh

                while True:
                    if not await owns_lease(guard):
                        raise RuntimeError("ALERT_OWNERSHIP_LOST")
                    await guard.commit()
                    stage = "decisions"
                    try:
                        await decisions(sessions, cfg)
                        stage = "outcomes"
                        await outcomes(sessions, cfg)
                        stage = "delivery"
                        await deliver(sessions, cfg, api)
                        stage = "refresh"
                        await refresh(sessions, cfg)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        async with sessions.begin() as s:
                            state = await checkpoint(s, "state:" + cfg.chat_ref)
                            state.update(status="DEGRADED", error="ALERT_CYCLE_UNAVAILABLE")
                            state.update(
                                error_stage=stage,
                                error_code=type(exc).__name__,
                                error_sqlstate=getattr(
                                    getattr(exc, "orig", None), "sqlstate", None
                                ),
                            )
                            await save(s, "state:" + cfg.chat_ref, state)
                    await asyncio.sleep(cfg.flip_alerts_poll_seconds)
            finally:
                if task:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                # Session locks survive pool check-in. Close the physical connection
                # even when initialization fails, to release ownership reliably.
                await guard.invalidate()
    finally:
        await api.close()
