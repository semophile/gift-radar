"""Durable watcher projection and append-only selection/result explanations."""

import hashlib
import json
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, func, select, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import (
    Base,
    History,
    OwnerObservation,
    ProviderReportedLastSaleRow,
    ProviderValueSnapshot,
)


class WatchState(Base):
    __tablename__ = "value_watch_states"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"), primary_key=True)
    next_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    current_priority: Mapped[int] = mapped_column(Integer, index=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    details: Mapped[dict] = mapped_column(JSON)


class WatchStateEvent(Base, History):
    __tablename__ = "value_watch_state_events"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"), index=True)
    event_key: Mapped[str] = mapped_column(String(160), unique=True)
    details: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        Index(
            "ix_watch_event_latest_clock",
            "gift_id",
            text("observed_at DESC"),
            text("ingested_at DESC"),
            text("id DESC"),
        ),
    )


async def record_selection(
    session,
    candidate,
    at,
    latest,
    complete_runs,
    partial_runs,
    *,
    selected=True,
    state=None,
    state_loaded=False,
    initial_stats=None,
    allocation=None,
):
    from app.value_info.priority import verified_complete_disappearance

    if not state_loaded:
        state = await session.get(WatchState, candidate.target.gift_id)
    old = dict(state.details) if state else dict(initial_stats or {})
    details = {
        **old,
        **(allocation or {}),
        "priority_event_key": candidate.priority_event_key or old.get("priority_event_key"),
        "priority_event_at": candidate.priority_event_at.isoformat()
        if candidate.priority_event_at
        else old.get("priority_event_at"),
        "priority_reason": list(candidate.reasons),
        "selection_reason": list(candidate.reasons),
        "priority_class": "P0"
        if candidate.priority >= 90
        else "P1"
        if candidate.priority >= 80
        else "P2"
        if candidate.last_poll
        else "P3",
        "last_priority_change_at": at.isoformat()
        if not state or state.current_priority != candidate.priority
        else old.get("last_priority_change_at"),
        "active_listing_state": latest["status"] if latest else "unknown",
        "listing_observed_at": latest["observed_at"].isoformat() if latest else None,
        "last_listing_price": str(latest["price"]) if latest else None,
        "last_listing_currency": latest["currency"] if latest else None,
        "last_valueinfo_checked_at": candidate.last_poll.isoformat()
        if candidate.last_poll
        else None,
        "times_checked": old.get("times_checked", 0),
        "unchanged_checks": old.get("unchanged_checks", 0),
        "baseline_obtained_at": old.get("baseline_obtained_at"),
        "previous_last_sale_date": old.get("previous_last_sale_date"),
        "previous_last_sale_price": old.get("previous_last_sale_price"),
        "last_listing_price_change_at": old.get("last_listing_price_change_at"),
        "last_complete_seen_at": old.get("last_complete_seen_at"),
        "last_partial_seen_at": old.get("last_partial_seen_at"),
    }
    if "observed_reprice" in candidate.reasons and (
        old.get("last_listing_price") != details["last_listing_price"]
        or old.get("last_listing_currency") != details["last_listing_currency"]
    ):
        details["last_listing_price_change_at"] = (candidate.priority_event_at or at).isoformat()
    if latest:
        scan_key = (latest["run_id"], latest["source"], latest["collection_id"], latest["currency"])
        if scan_key in complete_runs and scan_key not in partial_runs:
            details["last_complete_seen_at"] = latest["observed_at"].isoformat()
        else:
            details["last_partial_seen_at"] = latest["observed_at"].isoformat()
    pending = next(
        (
            reason
            for reason in candidate.reasons
            if reason
            in {"owner_changed_corroboration_only", "verified_complete_disappearance_not_sale"}
        ),
        None,
    )
    prior_pending = old.get("pending_confirmation_reason")
    old_expires = old.get("pending_confirmation_expires_at")
    same_event = old.get("priority_event_key") == candidate.priority_event_key
    if old_expires and datetime.fromisoformat(old_expires) <= at and same_event:
        pending = None
        details["pending_confirmation_expired"] = True
    elif prior_pending and not pending:
        pending = prior_pending
    details["pending_confirmation_reason"] = pending
    details["pending_confirmation_expires_at"] = (
        old_expires
        if prior_pending == pending and old_expires and same_event
        else (at + timedelta(hours=6)).isoformat()
        if pending
        else None
    )
    details["complete_disappearance_candidate"] = bool(
        latest and verified_complete_disappearance(latest, complete_runs, partial_runs)
    )
    if state is None:
        state = WatchState(
            gift_id=candidate.target.gift_id,
            next_due_at=at,
            current_priority=candidate.priority,
            observed_at=at,
            ingested_at=at,
            details=details,
        )
        session.add(state)
    else:
        state.current_priority = candidate.priority
        state.observed_at = at
        state.ingested_at = at
        state.details = details
    event_details = {
        **details,
        "current_priority": candidate.priority,
        "next_due_at": state.next_due_at.isoformat(),
        "selected": selected,
    }
    semantic_keys = (
        "priority_event_key",
        "priority_reason",
        "priority_class",
        "active_listing_state",
        "last_listing_price",
        "last_listing_currency",
        "pending_confirmation_reason",
        "complete_disappearance_candidate",
    )
    changed = any(old.get(k) != details.get(k) for k in semantic_keys)
    if selected or changed or not old:
        digest = hashlib.sha256(json.dumps(event_details, sort_keys=True).encode()).hexdigest()[:32]
        key = (
            f"selection:{candidate.target.gift_id}:{at.isoformat()}"
            if selected
            else f"queue:{candidate.target.gift_id}:{digest}"
        )
        await append_event(session, candidate.target.gift_id, key, at, event_details)


async def append_event(session, gift_id, key, at, details):
    from sqlalchemy.dialects.postgresql import insert

    await session.execute(
        insert(WatchStateEvent)
        .values(
            id=uuid5(NAMESPACE_URL, key),
            gift_id=gift_id,
            event_key=key,
            observed_at=at,
            ingested_at=at,
            details=details,
        )
        .on_conflict_do_nothing(index_elements=["event_key"])
    )


async def record_result(session, gift_id, run_id, at, error, settings):
    key = f"result:{run_id}:{gift_id}"
    if await session.scalar(select(WatchStateEvent.id).where(WatchStateEvent.event_key == key)):
        return
    state = await session.get(WatchState, gift_id)
    if state is None:
        return
    details = dict(state.details)
    if error is None:
        snapshots = (
            await session.scalars(
                select(ProviderValueSnapshot)
                .where(
                    ProviderValueSnapshot.gift_id == gift_id,
                    ProviderValueSnapshot.observed_at <= at,
                    ProviderValueSnapshot.ingested_at <= at,
                )
                .order_by(ProviderValueSnapshot.observed_at.desc())
                .limit(2)
            )
        ).all()
        if snapshots:
            newest = snapshots[0]
            changed = len(snapshots) > 1 and (
                newest.reported_sale_id,
                newest.reported_sale_quote_minor,
            ) != (snapshots[1].reported_sale_id, snapshots[1].reported_sale_quote_minor)
            details["unchanged_checks"] = (
                0 if changed else int(details.get("unchanged_checks", 0)) + 1
            )
            details["last_valueinfo_checked_at"] = newest.observed_at.isoformat()
            baseline = await session.scalar(
                select(ProviderValueSnapshot.observed_at)
                .where(
                    ProviderValueSnapshot.gift_id == gift_id,
                    ProviderValueSnapshot.observed_at <= at,
                    ProviderValueSnapshot.ingested_at <= at,
                )
                .order_by(ProviderValueSnapshot.observed_at)
                .limit(1)
            )
            details["baseline_obtained_at"] = baseline.isoformat() if baseline else None
            details["times_checked"] = int(
                await session.scalar(
                    select(func.count())
                    .select_from(ProviderValueSnapshot)
                    .where(
                        ProviderValueSnapshot.gift_id == gift_id,
                        ProviderValueSnapshot.observed_at <= at,
                        ProviderValueSnapshot.ingested_at <= at,
                    )
                )
                or 0
            )
            sale = (
                await session.get(ProviderReportedLastSaleRow, newest.reported_sale_id)
                if newest.reported_sale_id
                else None
            )
            details["previous_last_sale_date"] = sale.occurred_at.isoformat() if sale else None
            details["previous_last_sale_price"] = (
                str(newest.reported_sale_quote_minor)
                if newest.reported_sale_quote_minor is not None
                else None
            )
            details["previous_last_sale_currency"] = newest.currency
    owner = await session.scalar(
        select(OwnerObservation)
        .where(
            OwnerObservation.gift_id == gift_id,
            OwnerObservation.owner_changed.is_(True),
            OwnerObservation.observed_at <= at,
            OwnerObservation.ingested_at <= at,
            OwnerObservation.observed_at >= state.observed_at,
        )
        .order_by(OwnerObservation.observed_at.desc())
        .limit(1)
    )
    if owner:
        details["pending_confirmation_reason"] = "owner_changed_corroboration_only"
        details["pending_confirmation_expires_at"] = (at + timedelta(hours=6)).isoformat()
        details["pending_event_observed_at"] = owner.observed_at.isoformat()
    details["last_error_code"] = error
    expires = details.get("pending_confirmation_expires_at")
    if expires and datetime.fromisoformat(expires) <= at:
        details["pending_confirmation_reason"] = None
        details["pending_confirmation_expired"] = True
    state.next_due_at = at + timedelta(
        seconds=getattr(settings, "telegram_value_info_repeat_seconds", 3600)
        if error is None
        else 600
    )
    state.observed_at = at
    state.ingested_at = at
    state.details = details
    await append_event(
        session,
        gift_id,
        key,
        at,
        {
            **details,
            "next_due_at": state.next_due_at.isoformat(),
            "current_priority": state.current_priority,
            "result": "ok" if error is None else error,
        },
    )
