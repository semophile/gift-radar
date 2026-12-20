"""Append-only enrichment history. Fiat claims never modify listings or Sale records."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import String, cast, func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.domain import OwnerGiftObservation, ProviderGiftValue, VerifiedValueTarget, utcnow
from app.models import (
    Gift,
    GiftAlias,
    OfficialSaleEvidence,
    OwnerObservation,
    ProviderReportedLastSaleRow,
    ProviderValueSnapshot,
    ValueInfoAttempt,
    ValueInfoRun,
)
from app.value_info.evidence import official_transition

PROVENANCE = {
    "method": "payments.getUniqueStarGiftValueInfo",
    "contract": "https://core.telegram.org/constructor/payments.uniqueStarGiftValueInfo",
    "amount_unit": "provider_fiat_minor_units",
    "complete_sales_history": False,
    "transaction_receipt_verified": False,
    "fx_conversion": "provider_representation_only_no_local_conversion",
}


async def targets(session, limit: int) -> list[VerifiedValueTarget]:
    last_poll = (
        select(
            ProviderValueSnapshot.gift_id,
            func.max(ProviderValueSnapshot.observed_at).label("last_poll"),
        )
        .group_by(ProviderValueSnapshot.gift_id)
        .subquery()
    )
    last_attempt = (
        select(
            ValueInfoAttempt.gift_id, func.max(ValueInfoAttempt.observed_at).label("last_attempt")
        )
        .group_by(ValueInfoAttempt.gift_id)
        .subquery()
    )
    rows = (
        (
            await session.execute(
                select(Gift)
                .join(GiftAlias, GiftAlias.gift_id == Gift.id)
                .outerjoin(last_poll, last_poll.c.gift_id == Gift.id)
                .outerjoin(last_attempt, last_attempt.c.gift_id == Gift.id)
                .where(
                    Gift.collection_verified.is_(True),
                    Gift.telegram_slug.is_not(None),
                    Gift.telegram_gift_id.is_not(None),
                    Gift.telegram_slug.op("~")(r"^[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$"),
                    func.split_part(Gift.telegram_slug, "-", 2) == cast(Gift.number, String),
                    GiftAlias.source == "telegram",
                    GiftAlias.source_gift_id == Gift.telegram_gift_id,
                )
                .order_by(
                    last_attempt.c.last_attempt.asc().nulls_first(),
                    last_poll.c.last_poll.asc().nulls_first(),
                    Gift.id,
                )
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        VerifiedValueTarget(
            gift_id=row.id,
            telegram_slug=row.telegram_slug,
            telegram_gift_id=row.telegram_gift_id,
            collection_id=row.collection_id,
            number=row.number,
        )
        for row in rows
    ]


async def persist_value_info(
    session,
    target: VerifiedValueTarget,
    value: ProviderGiftValue,
    run_id: UUID,
    ingested_at: datetime | None = None,
) -> bool:
    ingested = ingested_at or utcnow()
    if ingested < value.observed_at or ingested > utcnow():
        raise ValueError("invalid_provider_recording_clock")
    # Check identity again at persistence; a display name is never sufficient.
    gift = await session.scalar(select(Gift).where(Gift.id == target.gift_id).with_for_update())
    alias = await session.scalar(
        select(GiftAlias.id).where(
            GiftAlias.gift_id == target.gift_id,
            GiftAlias.source == "telegram",
            GiftAlias.source_gift_id == target.telegram_gift_id,
        )
    )
    if (
        not gift
        or not gift.collection_verified
        or not alias
        or gift.telegram_slug != target.telegram_slug
        or gift.telegram_gift_id != target.telegram_gift_id
        or value.telegram_slug != target.telegram_slug
        or value.telegram_slug.rsplit("-", 1)[-1] != str(gift.number)
    ):
        raise ValueError("unverified_provider_identity")
    estimates = value.model_dump(mode="json", exclude={"last_sale"})
    replay = await session.scalar(
        select(ProviderValueSnapshot).where(
            ProviderValueSnapshot.gift_id == target.gift_id,
            ProviderValueSnapshot.source == "telegram",
            ProviderValueSnapshot.observed_at == value.observed_at,
        )
    )
    if replay is not None:
        same_sale = replay.reported_sale_id is None and value.last_sale is None
        if replay.reported_sale_id is not None and value.last_sale is not None:
            prior_sale = await session.get(ProviderReportedLastSaleRow, replay.reported_sale_id)
            same_sale = bool(
                prior_sale
                and prior_sale.occurred_at == value.last_sale.occurred_at
                and prior_sale.venue == value.last_sale.venue
                and replay.reported_sale_quote_minor == value.last_sale.price_minor
            )
        if replay.estimates != estimates or not same_sale:
            raise ValueError("provider_observation_identity_conflict")
        return False
    sale_id = None
    prior = await session.scalar(
        select(ProviderValueSnapshot)
        .where(
            ProviderValueSnapshot.gift_id == target.gift_id,
            ProviderValueSnapshot.observed_at < value.observed_at,
            ProviderValueSnapshot.ingested_at <= value.observed_at,
        )
        .order_by(ProviderValueSnapshot.observed_at.desc())
        .limit(1)
    )
    quote_changed = False
    if value.last_sale:
        sale = value.last_sale
        await session.execute(
            insert(ProviderReportedLastSaleRow)
            .values(
                id=uuid4(),
                gift_id=target.gift_id,
                source="telegram",
                occurred_at=sale.occurred_at,
                currency=value.currency,
                price_minor=sale.price_minor,
                venue=sale.venue,
                observed_at=value.observed_at,
                ingested_at=ingested,
                evidence={
                    **PROVENANCE,
                    "telegram_slug": target.telegram_slug,
                    "telegram_gift_id": target.telegram_gift_id,
                    "event_identity": "provider_gift_event_second_and_fragment_flag",
                    "identity_limitation": "same_second_events_cannot_be_disambiguated",
                    "price_semantics": "provider_fiat_representation_not_execution_currency",
                },
            )
            .on_conflict_do_nothing(constraint="uq_provider_last_sale_event")
        )
        existing = await session.scalar(
            select(ProviderReportedLastSaleRow).where(
                ProviderReportedLastSaleRow.gift_id == target.gift_id,
                ProviderReportedLastSaleRow.source == "telegram",
                ProviderReportedLastSaleRow.occurred_at == sale.occurred_at,
                ProviderReportedLastSaleRow.venue == sale.venue,
            )
        )
        assert existing is not None
        sale_id = existing.id
        quote_changed = (
            existing.currency != value.currency or existing.price_minor != sale.price_minor
        )
    inserted = await session.scalar(
        insert(ProviderValueSnapshot)
        .values(
            id=uuid4(),
            gift_id=target.gift_id,
            run_id=run_id,
            source="telegram",
            currency=value.currency,
            observed_at=value.observed_at,
            ingested_at=ingested,
            estimates=estimates,
            reported_sale_id=sale_id,
            reported_sale_quote_minor=value.last_sale.price_minor if value.last_sale else None,
            quality={
                **PROVENANCE,
                "identity_verified_from": "telegram_unique_id_slug_and_gift_alias",
                "reported_sale_quote_changed": quote_changed,
                "quote_change_is_not_new_sale": True,
                "missing_last_sale": value.last_sale is None,
                "initial_sale_date_unknown": value.initial_sale_at is None,
            },
        )
        .on_conflict_do_nothing(constraint="uq_provider_value_poll")
        .returning(ProviderValueSnapshot.id)
    )
    if inserted is not None and prior is not None and value.last_sale is not None:
        prior_claim = (
            await session.get(ProviderReportedLastSaleRow, prior.reported_sale_id)
            if prior.reported_sale_id
            else None
        )
        event_at = value.last_sale.occurred_at
        # Bootstrap, same event, late historical discovery, and revised fiat values
        # are not new live sales. Knowledge time is independent of event time.
        if official_transition(
            prior.observed_at,
            prior.ingested_at,
            prior_claim.occurred_at if prior_claim else None,
            value,
        ):
            await session.execute(
                insert(OfficialSaleEvidence)
                .values(
                    id=uuid4(),
                    gift_id=target.gift_id,
                    event_at=event_at,
                    currency=value.currency,
                    price_minor=value.last_sale.price_minor,
                    venue="fragment" if value.last_sale.venue == "fragment" else "unknown",
                    baseline_snapshot_id=prior.id,
                    provider_snapshot_id=inserted,
                    classification="CONFIRMED_OFFICIAL_SALE",
                    native_execution_price=None,
                    native_execution_currency=None,
                    observed_at=value.observed_at,
                    ingested_at=ingested,
                    evidence={
                        **PROVENANCE,
                        "baseline_observed_at": prior.observed_at.isoformat(),
                        "baseline_ingested_at": prior.ingested_at.isoformat(),
                        "baseline_last_sale_at": prior_claim.occurred_at.isoformat()
                        if prior_claim
                        else None,
                        "identity_verified": True,
                        "official_event_transition": True,
                        "native_execution_unknown_reason": (
                            "offer_auction_or_execution_receipt_unverified"
                        ),
                        "listing_disappearance_used_as_sale": False,
                    },
                )
                .on_conflict_do_nothing(constraint="uq_official_sale_transition")
            )
    return inserted is not None


async def persist_owner_observation(
    session,
    target: VerifiedValueTarget,
    value: OwnerGiftObservation,
    ingested_at: datetime | None = None,
) -> bool:
    ingested = ingested_at or utcnow()
    if value.observed_at > ingested or ingested > utcnow():
        raise ValueError("invalid_owner_recording_clock")
    gift = await session.scalar(select(Gift).where(Gift.id == target.gift_id).with_for_update())
    alias = await session.scalar(
        select(GiftAlias.id).where(
            GiftAlias.gift_id == target.gift_id,
            GiftAlias.source == "telegram",
            GiftAlias.source_gift_id == target.telegram_gift_id,
        )
    )
    if (
        not gift
        or not alias
        or not gift.collection_verified
        or value.gift_id != target.gift_id
        or gift.telegram_slug != value.telegram_slug
        or gift.telegram_gift_id != value.telegram_gift_id
        or gift.collection_id != value.collection_id
        or gift.number != value.number
        or target.telegram_slug != value.telegram_slug
        or target.telegram_gift_id != value.telegram_gift_id
        or target.collection_id != value.collection_id
        or target.number != value.number
    ):
        raise ValueError("unverified_owner_identity")
    prior = await session.scalar(
        select(OwnerObservation)
        .where(
            OwnerObservation.gift_id == target.gift_id,
            OwnerObservation.observed_at < value.observed_at,
            OwnerObservation.ingested_at <= value.observed_at,
        )
        .order_by(OwnerObservation.observed_at.desc())
        .limit(1)
    )
    same_key_scope = (
        prior is not None
        and value.owner_fingerprint_scope is not None
        and prior.quality.get("owner_fingerprint_scope") == value.owner_fingerprint_scope
    )
    changed = bool(
        same_key_scope
        and prior
        and prior.owner_fingerprint is not None
        and value.owner_fingerprint is not None
        and prior.owner_fingerprint != value.owner_fingerprint
    )
    row = dict(
        id=uuid4(),
        gift_id=target.gift_id,
        telegram_slug=value.telegram_slug,
        telegram_gift_id=value.telegram_gift_id,
        collection_id=value.collection_id,
        number=value.number,
        observed_at=value.observed_at,
        ingested_at=ingested,
        owner_fingerprint=value.owner_fingerprint,
        owner_changed=changed,
        attributes=[a.model_dump(mode="json") for a in value.attributes],
        native_asks=list(value.native_asks),
        quality={
            "method": "payments.getUniqueStarGift",
            "identity_verified": True,
            "owner_identity": "session_keyed_hmac_sha256_not_raw_wallet_or_id",
            "owner_fingerprint_scope": value.owner_fingerprint_scope,
            "owner_change_is_sale": False,
            "offers_possible": value.offers_possible,
            "auction_execution_ruled_out": False,
            "availability": "discrete_observation_only_not_continuous_proof",
            "burned": value.burned,
        },
    )
    replay = await session.scalar(
        select(OwnerObservation).where(
            OwnerObservation.gift_id == target.gift_id,
            OwnerObservation.observed_at == value.observed_at,
        )
    )
    if replay is not None:
        if any(
            getattr(replay, k) != row[k]
            for k in (
                "telegram_slug",
                "telegram_gift_id",
                "collection_id",
                "number",
                "owner_fingerprint",
                "attributes",
                "native_asks",
                "quality",
            )
        ):
            raise ValueError("owner_observation_identity_conflict")
        return False
    inserted = await session.scalar(
        insert(OwnerObservation)
        .values(**row)
        .on_conflict_do_nothing(constraint="uq_owner_observation")
        .returning(OwnerObservation.id)
    )
    return inserted is not None


async def hourly_budget_used(session, at: datetime) -> int:
    cutoff = at - timedelta(hours=1)
    count = await session.scalar(
        select(func.count())
        .select_from(ValueInfoAttempt)
        .where(
            ValueInfoAttempt.observed_at > cutoff,
        )
    )
    # Legacy spike runs predate the per-RPC ledger. Conservatively charge their
    # entire count until one hour after their last heartbeat/end, across restart.
    has_ledger = (
        select(ValueInfoAttempt.id).where(ValueInfoAttempt.run_id == ValueInfoRun.id).exists()
    )
    legacy = await session.scalar(
        select(func.coalesce(func.sum(ValueInfoRun.attempted), 0)).where(
            ~has_ledger,
            func.coalesce(ValueInfoRun.ended_at, ValueInfoRun.heartbeat_at, ValueInfoRun.started_at)
            > cutoff,
        )
    )
    return int(count or 0) + int(legacy or 0)


async def reserve_rpc(session, target: VerifiedValueTarget, run_id: UUID, method: str, budget: int):
    now = utcnow()
    if method not in {"payments.getUniqueStarGift", "payments.getUniqueStarGiftValueInfo"}:
        raise ValueError("watcher_method_not_read_only")
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 719304252})
    if await hourly_budget_used(session, now) >= budget:
        from app.adapters.base import SourceUnavailable

        raise SourceUnavailable("Value info hourly budget exhausted")
    session.add(
        ValueInfoAttempt(
            gift_id=target.gift_id, run_id=run_id, method=method, observed_at=now, ingested_at=now
        )
    )
    await session.flush()


async def values_as_of(session, gift_id: UUID, at: datetime, limit: int = 100) -> dict:
    values = (
        (
            await session.execute(
                select(ProviderValueSnapshot)
                .where(
                    ProviderValueSnapshot.gift_id == gift_id,
                    ProviderValueSnapshot.observed_at <= at,
                    ProviderValueSnapshot.ingested_at <= at,
                )
                .order_by(ProviderValueSnapshot.observed_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    sales = (
        (
            await session.execute(
                select(ProviderReportedLastSaleRow)
                .where(
                    ProviderReportedLastSaleRow.gift_id == gift_id,
                    ProviderReportedLastSaleRow.observed_at <= at,
                    ProviderReportedLastSaleRow.ingested_at <= at,
                )
                .order_by(ProviderReportedLastSaleRow.occurred_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "as_of": at,
        "gift_id": gift_id,
        "complete_sales_history": False,
        "estimates": [
            {
                "id": row.id,
                "observed_at": row.observed_at,
                "ingested_at": row.ingested_at,
                "values": row.estimates,
                "quality": row.quality,
                "reported_sale_id": row.reported_sale_id,
                "reported_sale_quote_minor": row.reported_sale_quote_minor,
            }
            for row in values
        ],
        "provider_reported_last_sales": [
            {
                "id": row.id,
                "occurred_at": row.occurred_at,
                "observed_at": row.observed_at,
                "ingested_at": row.ingested_at,
                "currency": row.currency,
                "price_minor": row.price_minor,
                "venue": row.venue,
                "evidence": row.evidence,
            }
            for row in sales
        ],
    }
