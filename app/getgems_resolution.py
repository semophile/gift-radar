"""Append-only late identity knowledge; never an execution or sale label.

Reuse immutable SystemEvent rows. Candidate matching requires an existing verified
collection mapping and canonical inventory; a display name alone is insufficient.
Verification additionally requires source-native confirmed identity evidence.
"""

from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import BigInteger, String, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.domain import utcnow
from app.identity.engine import CONFIRMED
from app.identity.models import IdentityEvidence
from app.models import CollectionAlias, CollectionRow, Gift, MarketplaceEvidence, SystemEvent

KIND = "getgems_late_identity_resolution"


async def append_resolution(session, source_event, gift, at: datetime, *, evidence=None) -> bool:
    """A candidate cannot verify itself; original source row remains immutable."""
    if at < max(source_event.observed_at, source_event.ingested_at) or at > utcnow():
        raise ValueError("resolution_knowledge_clock")
    if source_event.source != "getgems" or source_event.gift_id is not None:
        raise ValueError("resolution_requires_unresolved_getgems_event")
    if source_event.payload.get("canonical_identity_conflict") is True:
        raise ValueError("resolution_source_identity_conflict")
    if not gift.collection_verified or source_event.collection_id != gift.collection_id:
        raise ValueError("resolution_collection_mismatch")
    collection = await session.get(CollectionRow, gift.collection_id)
    alias = await session.scalar(
        select(CollectionAlias).where(
            CollectionAlias.source == "getgems",
            CollectionAlias.source_collection_id == source_event.source_collection_id,
            CollectionAlias.collection_id == gift.collection_id,
            CollectionAlias.created_at <= at,
        )
    )
    if (
        not collection
        or not alias
        or source_event.payload.get("data", {}).get("name")
        != (collection.name + " #" + str(gift.number))
    ):
        raise ValueError("resolution_candidate_basis_missing")
    status = "candidate"
    reference = str(alias.id)
    if evidence is not None:
        if (
            evidence.source != "getgems"
            or evidence.source_gift_id != source_event.source_asset_id
            or evidence.canonical_gift_id != gift.id
            or evidence.status != CONFIRMED
            or max(evidence.observed_at, evidence.ingested_at) > at
        ):
            raise ValueError("resolution_verification_basis_missing")
        status, reference = "verified", str(evidence.id)
    key = uuid5(NAMESPACE_URL, f"{KIND}:{source_event.id}:{gift.id}:{status}")
    recorded = utcnow()
    result = await session.execute(
        insert(SystemEvent)
        .values(
            id=key,
            kind=KIND,
            source="getgems",
            observed_at=at,
            ingested_at=recorded,
            details={
                "source_event_id": str(source_event.id),
                "canonical_gift_id": str(gift.id),
                "resolution_type": status,
                "evidence_reference": reference,
                "evidence_type": "confirmed_source_identity"
                if evidence
                else "verified_collection_inventory_candidate",
                "known_at_observation": False,
                "resolved_later": True,
                "execution_confirmed": False,
                "learning_sale_label_eligible": False,
            },
        )
        .on_conflict_do_nothing(index_elements=[SystemEvent.id])
        .returning(SystemEvent.id)
    )
    return result.scalar_one_or_none() is not None


def resolved_knowledge(source_event, events, at: datetime) -> dict:
    if max(source_event.observed_at, source_event.ingested_at) > at:
        return {"status": "unavailable", "canonical_gift_id": None}
    if source_event.gift_id is not None:
        return {"status": "known_at_observation", "canonical_gift_id": str(source_event.gift_id)}
    if not events:
        return {"status": "unresolved", "canonical_gift_id": None}
    gifts = {e.details["canonical_gift_id"] for e in events}
    if len(gifts) != 1:
        return {"status": "conflict", "canonical_gift_id": None}
    selected = next((e for e in events if e.details["resolution_type"] == "verified"), events[0])
    return {
        "status": selected.details["resolution_type"],
        "canonical_gift_id": next(iter(gifts)),
        "resolved_at": selected.observed_at.isoformat(),
        "execution_confirmed": False,
        "learning_sale_label_eligible": False,
        "known_at_observation": False,
    }


async def resolutions_as_of(session, source_events, at: datetime) -> dict:
    if len(source_events) > 200:
        raise ValueError("resolution_reader_capacity")
    events = (
        await session.scalars(
            select(SystemEvent)
            .where(
                SystemEvent.kind == KIND,
                SystemEvent.source == "getgems",
                SystemEvent.details["source_event_id"]
                .as_string()
                .in_([str(e.id) for e in source_events]),
                SystemEvent.observed_at <= at,
                SystemEvent.ingested_at <= at,
            )
            .order_by(
                SystemEvent.observed_at.desc(),
                SystemEvent.ingested_at.desc(),
                SystemEvent.id.desc(),
            )
            .limit(4001)
        )
    ).all()
    if len(events) > 4000:
        raise ValueError("resolution_reader_capacity")
    grouped: dict[str, list] = {}
    for event in events:
        grouped.setdefault(event.details["source_event_id"], []).append(event)
    return {e.id: resolved_knowledge(e, grouped.get(str(e.id), []), at) for e in source_events}


async def resolution_as_of(session, source_event, at: datetime) -> dict:
    return (await resolutions_as_of(session, [source_event], at))[source_event.id]


async def reconcile_late_candidates(session, at: datetime, limit: int = 200) -> int:
    """Bounded local join, no marketplace/Telegram RPC and no new worker."""
    if not 1 <= limit <= 200:
        raise ValueError("resolution_reconciliation_capacity")

    def has_resolution(status):
        return (
            select(SystemEvent.id)
            .where(
                SystemEvent.kind == KIND,
                SystemEvent.source == "getgems",
                SystemEvent.details["source_event_id"].as_string()
                == MarketplaceEvidence.id.cast(String),
                SystemEvent.details["canonical_gift_id"].as_string() == Gift.id.cast(String),
                SystemEvent.details["resolution_type"].as_string() == status,
                SystemEvent.observed_at <= at,
                SystemEvent.ingested_at <= at,
            )
            .exists()
        )

    latest_status = (
        select(IdentityEvidence.status)
        .where(
            IdentityEvidence.source == "getgems",
            IdentityEvidence.source_gift_id == MarketplaceEvidence.source_asset_id,
            IdentityEvidence.observed_at <= at,
            IdentityEvidence.ingested_at <= at,
        )
        .order_by(
            IdentityEvidence.observed_at.desc(),
            IdentityEvidence.ingested_at.desc(),
            IdentityEvidence.id.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )
    subjects = (
        select(MarketplaceEvidence.id.label("event_id"), Gift.id.label("gift_id"))
        .join(
            Gift,
            and_(
                Gift.collection_id == MarketplaceEvidence.collection_id,
                Gift.number
                == func.substring(
                    MarketplaceEvidence.payload["data"]["name"].as_string(),
                    r" #([1-9][0-9]{0,9})$",
                ).cast(BigInteger),
            ),
        )
        .join(CollectionRow, CollectionRow.id == Gift.collection_id)
        .join(
            CollectionAlias,
            and_(
                CollectionAlias.collection_id == Gift.collection_id,
                CollectionAlias.source == "getgems",
                CollectionAlias.source_collection_id == MarketplaceEvidence.source_collection_id,
                CollectionAlias.created_at <= at,
            ),
        )
        .where(
            MarketplaceEvidence.source == "getgems",
            MarketplaceEvidence.kind.like("history_%"),
            MarketplaceEvidence.gift_id.is_(None),
            Gift.collection_verified,
            MarketplaceEvidence.observed_at <= at,
            MarketplaceEvidence.ingested_at <= at,
            MarketplaceEvidence.payload["data"]["name"].as_string()
            == (CollectionRow.name + " #" + Gift.number.cast(String)),
        )
        .cte("late_candidate_subjects")
        .prefix_with("MATERIALIZED")
    )
    # Resolve the strict collection/number/name join before temporal subqueries.
    # Otherwise PostgreSQL may probe evidence for thousands of nonmatching gifts.
    joined = (
        select(MarketplaceEvidence, Gift)
        .join(subjects, subjects.c.event_id == MarketplaceEvidence.id)
        .join(Gift, Gift.id == subjects.c.gift_id)
        .where(
            or_(
                ~has_resolution("candidate"),
                and_(latest_status == CONFIRMED, ~has_resolution("verified")),
            )
        )
        .order_by(MarketplaceEvidence.observed_at, MarketplaceEvidence.id)
        .limit(limit)
    )
    created = 0
    for event, gift in (await session.execute(joined)).all():
        if event.payload.get("canonical_identity_conflict") is True:
            continue
        evidence = await session.scalar(
            select(IdentityEvidence)
            .where(
                IdentityEvidence.source == "getgems",
                IdentityEvidence.source_gift_id == event.source_asset_id,
                IdentityEvidence.observed_at <= at,
                IdentityEvidence.ingested_at <= at,
            )
            .order_by(
                IdentityEvidence.observed_at.desc(),
                IdentityEvidence.ingested_at.desc(),
                IdentityEvidence.id.desc(),
            )
            .limit(1)
        )
        created += int(await append_resolution(session, event, gift, at))
        if evidence and evidence.status == CONFIRMED and evidence.canonical_gift_id == gift.id:
            created += int(await append_resolution(session, event, gift, at, evidence=evidence))
    return created
