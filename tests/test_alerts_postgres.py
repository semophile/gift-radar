"""Dedicated PostgreSQL only: outbox races, restart, causality and immutable records."""

# ruff: noqa: F811
import asyncio
import copy
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.alerts import render
from app.alerts.outcomes import observe
from app.alerts.read_models import performance, refresh
from app.alerts.repository import (
    COMMAND,
    DELIVERY,
    INTENT,
    OUTCOME,
    SMOKE,
    SOURCE,
    SUPPRESS,
    checkpoint,
    event,
    identifier,
    queue,
    save,
)
from app.alerts.service import create_app
from app.alerts.transport import BotApi
from app.alerts.worker import (
    LOCK,
    decisions,
    deliver,
    handle_update,
    initialize,
    outcomes,
    owns_lease,
    run,
)
from app.domain import utcnow
from app.flip.repository import append_artifact
from app.flip.storage import FlipArtifact
from app.models import ListingSnapshot, MarketplaceEvidence, SystemEvent
from tests.test_alerts import config, payload
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401

pytestmark = pytest.mark.integration


async def test_disabled_followups_never_deliver_queued_unknown_updates(seeded):
    _, sessions, _, _ = seeded
    cfg = config(flip_alerts_outcome_updates=False, flip_alerts_getgems_only=True)
    key = uuid4()
    async with sessions.begin() as s:
        await queue(
            s,
            cfg,
            key,
            OUTCOME,
            {"category": "FOLLOWUP", "message": {"text": "unknown"}},
            category="FOLLOWUP",
        )

    class Api:
        async def request(self, *args, **kwargs):
            pytest.fail("Disabled followup must not call Telegram")

    await deliver(sessions, cfg, Api())
    async with sessions() as s:
        state = await checkpoint(s, f"queue:{cfg.chat_ref}:{key.hex}")
    assert state["phase"] == "EXPIRED"
    assert state["error"] == "OUTCOME_DELIVERY_DISABLED"


async def decision(sessions, data, *, ask="10", decision="WATCH", at=None):
    at = at or utcnow()
    quote = data.quotes[0]
    key = uuid4()
    s = payload(decision)
    s.update(
        id=str(key),
        gift_id=quote.gift_id,
        listing_id=quote.listing_id,
        observed_at=at.isoformat(),
        ingested_at=at.isoformat(),
        knowledge_cutoff=at.isoformat(),
        collection_id="42",
        ask=ask,
        policy={"analytics": {"stale_after_seconds": 900}},
    )
    async with sessions.begin() as db:
        await append_artifact(
            db,
            key=key,
            kind="decision",
            payload=s,
            observed_at=at,
            gift_id=UUID(quote.gift_id),
            collection_id="42",
        )
    return key, s


def client(cfg, calls, response=None):
    def respond(r):
        calls.append(r)
        return (
            response(r)
            if response
            else httpx.Response(200, json={"ok": True, "result": {"message_id": 100 + len(calls)}})
        )

    return BotApi(cfg, transport=httpx.MockTransport(respond), interval=0)


async def events(sessions, kind):
    async with sessions() as s:
        return (
            await s.scalars(
                select(SystemEvent).where(SystemEvent.source == SOURCE, SystemEvent.kind == kind)
            )
        ).all()


async def test_concurrent_decision_delivery_and_restart_exact_snapshot(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    calls = []
    await initialize(sessions, cfg)
    key, frozen = await decision(sessions, data)
    await asyncio.gather(decisions(sessions, cfg), decisions(sessions, cfg))
    intents = await events(sessions, INTENT)
    assert len(intents) == 1
    assert intents[0].details["decision_id"] == str(key)
    api = client(cfg, calls)
    try:
        await asyncio.gather(deliver(sessions, cfg, api), deliver(sessions, cfg, api))
        await initialize(sessions, cfg)
        await decisions(sessions, cfg)
        await deliver(sessions, cfg, api)
        assert len(calls) == 1
        assert (
            len(
                [
                    e
                    for e in await events(sessions, DELIVERY)
                    if e.details["delivery_status"] == "SENT"
                ]
            )
            == 1
        )
        async with sessions() as s:
            assert (await s.get(FlipArtifact, key)).payload == frozen
            p = await performance(s, cfg, utcnow())
            assert p["alerts"] == 1 and p["executions"] == 0
    finally:
        await api.close()


async def test_skip_unavailable_and_notification_only_cooldown(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    await initialize(sessions, cfg)
    await decision(sessions, data, decision="SKIP")
    await decision(sessions, data, decision=None)
    await decisions(sessions, cfg)
    assert not await events(sessions, INTENT)
    await decision(sessions, data)
    await decisions(sessions, cfg)
    await decision(sessions, data, ask="9.99")
    await decisions(sessions, cfg)
    assert len(await events(sessions, INTENT)) == 1
    assert len(await events(sessions, SUPPRESS)) == 1
    await decision(sessions, data, ask="8.9")
    await decisions(sessions, cfg)
    assert len(await events(sessions, INTENT)) == 2


async def test_crash_or_uncertain_delivery_never_resends(seeded):
    engine, sessions, _, data = seeded
    cfg = config()
    calls = []
    await initialize(sessions, cfg)
    await decision(sessions, data)
    await decisions(sessions, cfg)

    def timeout(r):
        raise httpx.ReadTimeout("private request", request=r)

    api = client(cfg, calls, timeout)
    try:
        await deliver(sessions, cfg, api)
        await initialize(sessions, cfg)
        await deliver(sessions, cfg, api)
        assert len(calls) == 1
        result = await events(sessions, DELIVERY)
        assert result[-1].details["delivery_status"] == "UNKNOWN"
        assert not (await performance_from(sessions, cfg))["alerts"]
        with pytest.raises(DBAPIError):
            async with engine.begin() as c:
                await c.execute(
                    text("UPDATE system_events SET details='{}' WHERE source='flip_alerts'")
                )
    finally:
        await api.close()


async def performance_from(sessions, cfg):
    async with sessions() as s:
        return await performance(s, cfg, utcnow())


async def test_started_reservation_after_crash_is_unknown(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    calls = []
    await initialize(sessions, cfg)
    await decision(sessions, data)
    await decisions(sessions, cfg)
    root = (await events(sessions, INTENT))[0]
    scope = f"queue:{cfg.chat_ref}:{root.id.hex}"
    async with sessions.begin() as s:
        q = await checkpoint(s, scope)
        q.update(phase="STARTED", attempt=1)
        await save(s, scope, q)
    await initialize(sessions, cfg)
    api = client(cfg, calls)
    try:
        await deliver(sessions, cfg, api)
        assert not calls
        async with sessions() as s:
            assert (await checkpoint(s, scope))["phase"] == "UNKNOWN"
    finally:
        await api.close()


async def test_retry_after_persisted_and_test_excluded_from_performance(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    calls = []
    await initialize(sessions, cfg)
    key = identifier(cfg.chat_ref, "synthetic-test")
    async with sessions.begin() as s:
        await queue(
            s,
            cfg,
            key,
            SMOKE,
            {"snapshot": payload("SKIP"), "message": {"text": "TEST"}},
            category="TEST",
        )

    def response(r):
        if len(calls) == 1:
            return httpx.Response(
                429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 120}}
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    api = client(cfg, calls, response)
    try:
        await deliver(sessions, cfg, api)
        scope = f"queue:{cfg.chat_ref}:{key.hex}"
        async with sessions.begin() as s:
            q = await checkpoint(s, scope)
            assert q["phase"] == "RETRY" and q["next_epoch"] > utcnow().timestamp() + 100
            assert (await checkpoint(s, "transport:" + cfg.chat_ref))[
                "cooldown_until"
            ] > utcnow().timestamp()
            q["next_epoch"] = 0
            await save(s, scope, q)
        api.cooldown_until = 0
        await deliver(sessions, cfg, api)
        await initialize(sessions, cfg)
        await deliver(sessions, cfg, api)
        assert len(calls) == 2
        assert (await performance_from(sessions, cfg))["alerts"] == 0
    finally:
        await api.close()


async def test_late_commit_and_both_clocks_not_lost(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    await initialize(sessions, cfg)
    early, s = await decision(sessions, data)
    await decisions(sessions, cfg)
    # Older creation clocks committed after a newer consumer pass: anti-join still sees it.
    key = uuid4()
    s = copy.deepcopy(s)
    s["id"] = str(key)
    s["ask"] = "8"
    async with sessions.begin() as db:
        db.add(
            FlipArtifact(
                id=key,
                kind="decision",
                version="synthetic",
                gift_id=UUID(s["gift_id"]),
                payload=s,
                observed_at=clock_of(s),
                ingested_at=clock_of(s),
            )
        )
    await decisions(sessions, cfg)
    assert len(await events(sessions, INTENT)) == 2
    _, future = await decision(sessions, data, at=utcnow() - timedelta(seconds=1))
    future["ingested_at"] = (utcnow() + timedelta(days=1)).isoformat()
    future["id"] = str(uuid4())
    async with sessions.begin() as db:
        await append_artifact(
            db,
            key=UUID(future["id"]),
            kind="decision",
            payload=future,
            observed_at=utcnow(),
            gift_id=UUID(future["gift_id"]),
        )
    await decisions(sessions, cfg)
    assert any(
        "UPSTREAM_DECISION_UNAVAILABLE" in r.details["reasons"]
        for r in await events(sessions, SUPPRESS)
    )


def clock_of(s):
    from datetime import datetime

    return datetime.fromisoformat(s["knowledge_cutoff"])


@pytest.mark.parametrize("action", ["why", "comp", "vis", "out", "stat", "invalid"])
async def test_private_bounded_callbacks_replay_and_other_chat_denied(seeded, action):
    _, sessions, _, data = seeded
    cfg = config()
    calls = []
    await initialize(sessions, cfg)
    await decision(sessions, data)
    await decisions(sessions, cfg)
    root = (await events(sessions, INTENT))[0]
    frozen = copy.deepcopy(root.details)
    update = {
        "update_id": 17,
        "callback_query": {
            "id": "safe-callback-id",
            "from": {"id": 12345},
            "message": {"chat": {"type": "private", "id": 12345}},
            "data": action + ":" + root.id.hex,
        },
    }
    api = client(cfg, calls)
    try:
        await handle_update(sessions, cfg, api, update)
        await handle_update(sessions, cfg, api, update)
        assert len(await events(sessions, COMMAND)) == 1
        assert (await events(sessions, INTENT))[0].details == frozen
        update["update_id"] = 18
        update["callback_query"]["from"]["id"] = 999
        await handle_update(sessions, cfg, api, update)
        assert len(await events(sessions, COMMAND)) == 1
        assert all(r.url.path.endswith("answerCallbackQuery") for r in calls)
    finally:
        await api.close()


async def test_outcomes_future_ingestion_transfer_is_not_execution_and_horizon_asof(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    quote = data.quotes[0]
    sent = utcnow() - timedelta(hours=7)
    s = payload()
    s.update(gift_id=quote.gift_id, listing_id=quote.listing_id, freshness_seconds=900)
    async with sessions.begin() as db:
        run_id = await db.scalar(select(ListingSnapshot.run_id).limit(1))
        db.add_all(
            [
                ListingSnapshot(
                    listing_id=UUID(quote.listing_id),
                    run_id=run_id,
                    status="listed",
                    currency="TON",
                    price=9,
                    observed_at=sent + timedelta(minutes=59),
                    ingested_at=sent + timedelta(minutes=59),
                ),
                ListingSnapshot(
                    listing_id=UUID(quote.listing_id),
                    run_id=run_id,
                    status="listed",
                    currency="TON",
                    price=100,
                    observed_at=sent + timedelta(minutes=58),
                    ingested_at=utcnow() + timedelta(hours=1),
                ),
                MarketplaceEvidence(
                    source="tonapi",
                    kind="verification",
                    record_key="test-transfer",
                    gift_id=UUID(quote.gift_id),
                    event_at=sent + timedelta(hours=2),
                    observed_at=sent + timedelta(hours=2),
                    ingested_at=sent + timedelta(hours=2),
                    payload={
                        "verification_status": "NFT_TRANSFER_VERIFIED",
                        "execution_confirmed": False,
                    },
                ),
            ]
        )
    async with sessions() as db:
        first = await observe(db, s, sent, sent + timedelta(hours=1))
        later = await observe(db, s, sent, utcnow())
    assert first["ask_after"] == "9.000000000" and not first["transfer"]
    assert later["transfer"] and not later["execution"] and later["execution_price"] is None
    assert later["listing_status"] == "CENSORED_UNKNOWN"
    root = uuid4()
    async with sessions.begin() as db:
        await event(
            db,
            INTENT,
            root,
            {
                "chat_ref": cfg.chat_ref,
                "snapshot": s,
                "category": "ALERT",
                "root_alert_id": str(root),
            },
        )
        await save(
            db,
            f"track:{cfg.chat_ref}:{root.hex}",
            {
                "root_id": str(root),
                "sent_at": sent.isoformat(),
                "message_id": 42,
                "completed": [],
                "phase": "ACTIVE",
                "next_epoch": 0,
            },
        )
    await outcomes(sessions, cfg)
    await outcomes(sessions, cfg)
    rows = await events(sessions, OUTCOME)
    horizons = [r.details["outcome"] for r in rows if r.details["outcome"].get("matured_horizons")]
    assert len(horizons) == 2
    one = next(h for h in horizons if h["matured_horizons"] == [3600])
    assert one["ask_after"] == "9.000000000" and not one["transfer"]
    assert all(h["execution_price"] is None for h in horizons)


async def test_service_get_is_read_only_and_single_owner(seeded):
    engine, sessions, db_cfg, data = seeded
    cfg = config()
    await initialize(sessions, cfg)
    app = create_app(cfg, db_cfg)
    async with sessions() as s:
        before = await s.scalar(select(func.count()).select_from(SystemEvent))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for _ in range(2):
            result = await c.get("/alerts/status")
            assert result.status_code == 200 and "12345" not in result.text
        assert (await c.post("/alerts/status")).status_code == 405
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(SystemEvent)) == before
    async with engine.connect() as first, engine.connect() as second:
        assert await first.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK})
        assert not await second.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK})
        await first.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK})


async def test_failed_initialization_releases_session_lock(seeded, monkeypatch):
    engine, sessions, _, _ = seeded

    async def fail(*args):
        raise RuntimeError("synthetic database outage")

    monkeypatch.setattr("app.alerts.worker.initialize", fail)
    with pytest.raises(RuntimeError):
        await run(engine, sessions, config())
    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK})
        await connection.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK})


async def test_unexpected_bot_failure_does_not_mutate_core(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    await initialize(sessions, cfg)
    key, frozen = await decision(sessions, data)
    await decisions(sessions, cfg)

    class Down:
        async def request(self, *args):
            raise RuntimeError("untrusted private body")

    await deliver(sessions, cfg, Down())
    async with sessions() as s:
        assert (await s.get(FlipArtifact, key)).payload == frozen
    assert (await events(sessions, DELIVERY))[-1].details["delivery_status"] == "UNKNOWN"


async def test_ask_returns_to_previous_state_is_new_append_only_transition(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    q = data.quotes[0]
    root = uuid4()
    sent = utcnow() - timedelta(minutes=5)
    snapshot = payload()
    snapshot.update(gift_id=q.gift_id, listing_id=q.listing_id, freshness_seconds=900)
    scope = f"track:{cfg.chat_ref}:{root.hex}"
    async with sessions.begin() as s:
        await event(
            s, INTENT, root, {"chat_ref": cfg.chat_ref, "snapshot": snapshot, "category": "ALERT"}
        )
        await save(
            s,
            scope,
            {
                "root_id": str(root),
                "sent_at": sent.isoformat(),
                "message_id": 42,
                "completed": [],
                "phase": "ACTIVE",
                "next_epoch": 0,
            },
        )
        run_id = await s.scalar(select(ListingSnapshot.run_id).limit(1))
    for price in (10, 9, 10):
        async with sessions.begin() as s:
            at = utcnow()
            s.add(
                ListingSnapshot(
                    listing_id=UUID(q.listing_id),
                    run_id=run_id,
                    status="listed",
                    currency="TON",
                    price=price,
                    observed_at=at,
                    ingested_at=at,
                )
            )
            state = await checkpoint(s, scope)
            state["next_epoch"] = 0
            await save(s, scope, state)
        await outcomes(sessions, cfg)
    rows = await events(sessions, OUTCOME)
    assert len(rows) == 3
    assert len({r.id for r in rows}) == 3
    assert sum(r.details["outcome"]["ask_after"] == "10.000000000" for r in rows) == 2


async def test_precomputed_status_real_postgres_json_grouping(seeded, monkeypatch):
    _, sessions, _, data = seeded
    cfg = config()
    await initialize(sessions, cfg)
    await decision(sessions, data, decision="WATCH")
    await decision(sessions, data, decision="SKIP")

    async def get(self, url):
        if url.endswith("/learning/status"):
            return httpx.Response(
                200, json={"state": "waiting", "last_completed": {"trained": 7, "validated": 0}}
            )
        return httpx.Response(200, json={"status": "ok", "cycle": {"at": utcnow().isoformat()}})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    await refresh(sessions, cfg, force=True)
    async with sessions() as s:
        status = await checkpoint(s, "state:" + cfg.chat_ref)
        assert status["status"] == "ONLINE"
        assert (
            status["decisions_today"] == 2
            and status["watch_today"] == 1
            and status["strong_today"] == 0
        )
        assert status["core"]["learning"]["last_completed"]["trained"] == 7
        assert status["sent_24h"] == 0 and status["performance"]["alerts"] == 0


async def test_lease_cannot_survive_physical_reconnection(seeded):
    engine, _, _, _ = seeded
    async with engine.connect() as connection:
        assert not await owns_lease(connection)
        assert await connection.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK})
        await connection.commit()
        assert await owns_lease(connection)
        await connection.commit()
        await connection.invalidate()
        assert not await owns_lease(connection)


def admin_message(update_id, text):
    return {
        "update_id": update_id,
        "message": {"from": {"id": 12345}, "chat": {"type": "private", "id": 12345}, "text": text},
    }


async def test_start_only_onboarding_explicit_test_and_private_debug(seeded):
    _, sessions, _, data = seeded
    cfg = config(flip_alerts_smoke_test_once=True)
    calls = []
    await initialize(sessions, cfg)
    key, frozen = await decision(sessions, data, decision="SKIP")
    api = client(cfg, calls)
    try:
        await handle_update(sessions, cfg, api, admin_message(100, "/start"))
        assert not await events(sessions, SMOKE)
        rows = await events(sessions, COMMAND)
        assert len(rows) == 1 and rows[0].details["message"]["text"] == render.ONBOARDING
        await handle_update(sessions, cfg, api, admin_message(101, "/testalert"))
        test = (await events(sessions, SMOKE))[0]
        assert test.details["message"]["text"].startswith("🧪 TEST — НЕ СИГНАЛ")
        assert "SKIP" not in test.details["message"]["text"]
        await handle_update(sessions, cfg, api, admin_message(102, "/debugdecision " + str(key)))
        rows = await events(sessions, COMMAND)
        assert any("SKIP" in r.details["message"]["text"] for r in rows)
        await deliver(sessions, cfg, api)
        assert (await performance_from(sessions, cfg))["alerts"] == 0
        async with sessions() as s:
            assert (await s.get(FlipArtifact, key)).payload == frozen
    finally:
        await api.close()


async def test_double_click_debounce_does_not_suppress_intentional_commands(seeded):
    _, sessions, _, data = seeded
    cfg = config()
    calls = []
    await initialize(sessions, cfg)
    await decision(sessions, data)
    await decisions(sessions, cfg)
    root = (await events(sessions, INTENT))[0]
    update = {
        "update_id": 1,
        "callback_query": {
            "id": "first",
            "from": {"id": 12345},
            "message": {"chat": {"type": "private", "id": 12345}},
            "data": "why:" + root.id.hex,
        },
    }
    api = client(cfg, calls)
    try:
        await handle_update(sessions, cfg, api, update)
        update["update_id"] = 2
        update["callback_query"]["id"] = "second"
        await handle_update(sessions, cfg, api, update)
        assert len(await events(sessions, COMMAND)) == 1 and len(calls) == 2
        await handle_update(sessions, cfg, api, admin_message(3, "/status"))
        await handle_update(sessions, cfg, api, admin_message(4, "/status"))
        assert len(await events(sessions, COMMAND)) == 3
    finally:
        await api.close()
