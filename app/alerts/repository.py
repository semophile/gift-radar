"""Existing immutable SystemEvent ledger + mutable checkpoint/outbox projections."""

import json
import re
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Float, Index, String, cast, select, text
from sqlalchemy.dialects.postgresql import insert

from app.domain import utcnow
from app.flip.storage import FlipArtifact
from app.models import MarketplaceCheckpoint, SystemEvent

SOURCE = "flip_alerts"
INTENT = "flip_alert_intent"
SUPPRESS = "flip_alert_suppression"
DELIVERY = "flip_alert_delivery"
OUTCOME = "flip_alert_outcome"
COMMAND = "flip_alert_command"
SMOKE = "flip_alert_test"
ELIGIBLE_SQL = "kind='decision' AND payload->'opportunity'->>'decision' IN ('WATCH','STRONG_WATCH')"
HANDLED_SQL = (
    "source='flip_alerts' AND kind IN ('flip_alert_intent','flip_alert_suppression') "
    "AND details->>'decision_id' IS NOT NULL"
)
QUEUE_SQL = (
    "source='flip_alerts' AND scope LIKE 'queue:%' "
    "AND state->>'phase' IN ('PENDING','RETRY','STARTED')"
)

# Add indexes only; do not change a core model, artifact kind, or historical payload.
Index(
    "ix_flip_alert_eligible_stream",
    FlipArtifact.ingested_at,
    FlipArtifact.id,
    postgresql_where=text(ELIGIBLE_SQL),
)
Index(
    "uq_flip_alert_handled_decision",
    SystemEvent.details["chat_ref"].as_string(),
    SystemEvent.details["decision_id"].as_string(),
    unique=True,
    postgresql_where=text(HANDLED_SQL),
)
Index(
    "ix_alert_scope_kind_clock",
    SystemEvent.kind,
    SystemEvent.details["chat_ref"].as_string(),
    SystemEvent.ingested_at,
    SystemEvent.id,
    postgresql_where=text("source='flip_alerts'"),
)
Index(
    "ix_alert_due_queue",
    cast(MarketplaceCheckpoint.state["next_epoch"].as_string(), Float),
    MarketplaceCheckpoint.scope,
    postgresql_where=text(QUEUE_SQL),
)


def identifier(*parts):
    return uuid5(NAMESPACE_URL, "gift-radar-alerts:" + ":".join(map(str, parts)))


def clean(value):
    return json.loads(json.dumps(value, default=str))


async def event(session, kind: str, key: UUID, details: dict, at: datetime | None = None):
    at = at or utcnow()
    if at > utcnow():
        raise ValueError("alert_future_recording_clock")
    encoded = json.dumps(details, default=str)
    if len(encoded) > 300_000 or re.search(r"\b[0-9]{8,12}:[A-Za-z0-9_-]{30,}\b", encoded):
        raise ValueError("alert_payload_denied")
    result = await session.execute(
        insert(SystemEvent)
        .values(
            id=key,
            kind=kind,
            source=SOURCE,
            observed_at=at,
            ingested_at=utcnow(),
            details=clean(details),
        )
        .on_conflict_do_nothing()
        .returning(SystemEvent.id)
    )
    return result.scalar_one_or_none() is not None


async def checkpoint(session, scope):
    row = await session.get(MarketplaceCheckpoint, (SOURCE, scope))
    return dict(row.state) if row else {}


async def save(session, scope, state):
    stmt = insert(MarketplaceCheckpoint).values(
        source=SOURCE, scope=scope, observed_at=utcnow(), state=clean(state)
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["source", "scope"],
            set_={"observed_at": stmt.excluded.observed_at, "state": stmt.excluded.state},
        )
    )


async def queue(session, cfg, key, kind, details, *, root=None, category="ALERT", expires=None):
    details = {
        **details,
        "chat_ref": cfg.chat_ref,
        "category": category,
        "root_alert_id": str(root or key),
    }
    added = await event(session, kind, key, details)
    if added:
        await save(
            session,
            f"queue:{cfg.chat_ref}:{key.hex}",
            {
                "intent_id": str(key),
                "category": category,
                "root_alert_id": str(root or key),
                "chat_ref": cfg.chat_ref,
                "phase": "PENDING",
                "attempt": 0,
                "next_epoch": 0,
                "expires_at": expires.isoformat() if expires else None,
            },
        )
    return added


async def new_decisions(session, cfg, activation, at):
    # The partial index contains eligible decisions only. Anti-join, rather than
    # an unsafe commit-order cursor, also catches a transaction that commits late.
    handled = (
        select(SystemEvent.id)
        .where(
            text(HANDLED_SQL),
            SystemEvent.details["chat_ref"].as_string() == cfg.chat_ref,
            SystemEvent.details["decision_id"].as_string() == cast(FlipArtifact.id, String),
        )
        .exists()
    )
    return (
        await session.scalars(
            select(FlipArtifact)
            .where(
                text(ELIGIBLE_SQL),
                (FlipArtifact.version == "getgems-liquidity-v1")
                if cfg.getgems_only
                else (FlipArtifact.version != "getgems-liquidity-v1"),
                FlipArtifact.ingested_at >= activation,
                FlipArtifact.ingested_at <= at,
                FlipArtifact.observed_at <= at,
                ~handled,
            )
            .order_by(FlipArtifact.ingested_at, FlipArtifact.id)
            .limit(cfg.flip_alerts_batch_size)
        )
    ).all()


async def due(session, cfg, at):
    return (
        await session.scalars(
            select(MarketplaceCheckpoint)
            .where(
                text(QUEUE_SQL),
                MarketplaceCheckpoint.scope.like("queue:" + cfg.chat_ref + ":%"),
                cast(MarketplaceCheckpoint.state["next_epoch"].as_string(), Float)
                <= at.timestamp(),
            )
            .order_by(
                cast(MarketplaceCheckpoint.state["next_epoch"].as_string(), Float),
                MarketplaceCheckpoint.scope,
            )
            .limit(cfg.flip_alerts_max_sends_per_cycle)
        )
    ).all()


async def get_intent(session, key, chat_ref):
    row = await session.get(SystemEvent, key)
    if not row or row.source != SOURCE or row.kind not in (INTENT, SMOKE, COMMAND, OUTCOME):
        return None
    return row if row.details.get("chat_ref") == chat_ref else None
