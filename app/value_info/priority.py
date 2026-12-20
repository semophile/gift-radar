"""Bounded watcher selection. Absence from a partial scan never creates urgency."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import String, cast, func, select

from app.domain import VerifiedValueTarget
from app.models import (
    CollectionSnapshot,
    Gift,
    GiftAlias,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    OfficialSaleEvidence,
    OwnerObservation,
    ProviderReportedLastSaleRow,
    ProviderValueSnapshot,
    Signal,
    SystemEvent,
    ValueInfoAttempt,
)
from app.value_info.repository import targets


@dataclass(frozen=True)
class WatchCandidate:
    target: VerifiedValueTarget
    priority: int
    reasons: tuple[str, ...]
    last_attempt: datetime | None
    last_poll: datetime | None
    stratum: tuple[str, ...]
    discovery_at: datetime | None = None
    priority_event_key: str | None = None
    priority_event_at: datetime | None = None


def choose(
    candidates: list[WatchCandidate],
    limit: int,
    *,
    allocation_index: int = 0,
    cohort_coverage: dict[str, int] | None = None,
    quotas: tuple[int, int, int] | None = None,
    lane_details: dict | None = None,
) -> list[VerifiedValueTarget]:
    """Stratified bounded bootstrap plus revisits, with failure-attempt fairness."""
    selected: list[VerifiedValueTarget] = []
    used = set()
    buckets: dict[tuple[str, ...], int] = {}
    cohorts = dict(cohort_coverage or {})
    candidates = list(candidates)
    # Reserve revisit slots so historical bootstrap cannot consume the entire stream.
    while candidates and len(selected) < limit:
        revisits = [c for c in candidates if c.last_poll is not None]
        bootstrap = [c for c in candidates if c.last_poll is None]
        pool = candidates
        lane = None
        if quotas is not None:
            cycle = quota_cycle(quotas)
            lane = cycle[(allocation_index + len(selected)) % len(cycle)]
            high = [c for c in candidates if c.priority >= 80]
            pool = (
                high if lane == "high" else revisits if lane == "repeat" else bootstrap
            ) or candidates
        elif (allocation_index + len(selected)) % 2 == 0 and revisits:
            pool = revisits
        elif bootstrap:
            pool = bootstrap
        winner = min(
            pool,
            key=lambda c: (
                (c.last_attempt.timestamp() if c.last_attempt else float("-inf"))
                if lane == "explore"
                else -(c.priority // 10),
                (c.discovery_at.timestamp() if c.discovery_at else float("-inf"))
                if lane == "explore"
                else float("-inf"),
                cohorts.get(c.stratum[0], 0) if c.last_poll is None else 0,
                buckets.get(c.stratum, 0),
                c.last_attempt.timestamp() if c.last_attempt else float("-inf"),
                str(c.target.gift_id),
            ),
        )
        if winner.target.gift_id not in used:
            if lane_details is not None:
                actual_lane = (
                    "high" if winner.priority >= 80 else "repeat" if winner.last_poll else "explore"
                )
                lane_details[winner.target.gift_id] = {
                    "poll_lane": lane or actual_lane,
                    "selected_candidate_class": actual_lane,
                    "allocation_index": allocation_index + len(selected),
                }
            selected.append(winner.target)
            used.add(winner.target.gift_id)
            buckets[winner.stratum] = buckets.get(winner.stratum, 0) + 1
            cohorts[winner.stratum[0]] = cohorts.get(winner.stratum[0], 0) + 1
        candidates.remove(winner)
    return selected


def price_bin(price: Decimal | None) -> str:
    if price is None:
        return "unknown"
    for edge in (Decimal(1), Decimal(5), Decimal(20), Decimal(100), Decimal(1000)):
        if price < edge:
            return "below_" + str(edge)
    return "above_1000"


def verified_complete_disappearance(
    row, complete_runs: set, partial_runs: set | None = None
) -> bool:
    if row["status"] != "missing_unconfirmed":
        return False
    scope = (row["run_id"], row["source"], row["collection_id"])
    exact = (*scope, row["currency"])
    partial = partial_runs or set()
    # An explicit partial currency scan takes precedence over any empty NONE fallback.
    if exact in partial:
        return False
    if exact in complete_runs:
        return True
    # NONE is the existing canonical convention for a verified empty full scan.
    empty = (*scope, "NONE")
    return empty in complete_runs and empty not in partial


async def watch_targets(
    session, at: datetime, limit: int, capacity: int, *, settings=None
) -> list[VerifiedValueTarget]:
    base = await targets(session, capacity)
    # Keep a bounded revisit pool even while unobserved gifts fill the bootstrap pool.
    watched_ids = (
        (
            await session.execute(
                select(ProviderValueSnapshot.gift_id)
                .group_by(ProviderValueSnapshot.gift_id)
                .order_by(func.max(ProviderValueSnapshot.observed_at))
                .limit(capacity // 2)
            )
        )
        .scalars()
        .all()
    )
    if watched_ids:
        seen = {t.gift_id for t in base}
        rows = (
            (
                await session.execute(
                    select(Gift)
                    .join(GiftAlias, GiftAlias.gift_id == Gift.id)
                    .where(
                        Gift.id.in_(watched_ids),
                        Gift.collection_verified.is_(True),
                        GiftAlias.source == "telegram",
                        GiftAlias.source_gift_id == Gift.telegram_gift_id,
                        Gift.telegram_slug.op("~")(r"^[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$"),
                        func.split_part(Gift.telegram_slug, "-", 2) == cast(Gift.number, String),
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            if row.id not in seen and row.telegram_slug and row.telegram_gift_id:
                try:
                    base.append(
                        VerifiedValueTarget(
                            gift_id=row.id,
                            telegram_slug=row.telegram_slug,
                            telegram_gift_id=row.telegram_gift_id,
                            collection_id=row.collection_id,
                            number=row.number,
                        )
                    )
                except ValueError:
                    continue
    if not base:
        return []
    ids = [t.gift_id for t in base]
    from app.value_info.state import WatchState

    states = {}
    if settings is not None:
        states = {
            r.gift_id: r
            for r in (
                await session.scalars(select(WatchState).where(WatchState.gift_id.in_(ids)))
            ).all()
        }
    polls = dict(
        (
            await session.execute(
                select(ProviderValueSnapshot.gift_id, func.max(ProviderValueSnapshot.observed_at))
                .where(
                    ProviderValueSnapshot.gift_id.in_(ids),
                    ProviderValueSnapshot.observed_at <= at,
                    ProviderValueSnapshot.ingested_at <= at,
                )
                .group_by(ProviderValueSnapshot.gift_id)
            )
        ).all()
    )
    initial_stats = {}
    if settings is not None:
        stats = (
            await session.execute(
                select(
                    ProviderValueSnapshot.gift_id,
                    func.min(ProviderValueSnapshot.observed_at),
                    func.count(),
                )
                .where(
                    ProviderValueSnapshot.gift_id.in_(ids),
                    ProviderValueSnapshot.observed_at <= at,
                    ProviderValueSnapshot.ingested_at <= at,
                )
                .group_by(ProviderValueSnapshot.gift_id)
            )
        ).all()
        initial_stats = {
            gift_id: {"baseline_obtained_at": first.isoformat(), "times_checked": count}
            for gift_id, first, count in stats
        }
        latest_values = (
            await session.execute(
                select(ProviderValueSnapshot, ProviderReportedLastSaleRow)
                .outerjoin(
                    ProviderReportedLastSaleRow,
                    ProviderReportedLastSaleRow.id == ProviderValueSnapshot.reported_sale_id,
                )
                .where(
                    ProviderValueSnapshot.gift_id.in_(ids),
                    ProviderValueSnapshot.observed_at <= at,
                    ProviderValueSnapshot.ingested_at <= at,
                )
                .order_by(
                    ProviderValueSnapshot.gift_id,
                    ProviderValueSnapshot.observed_at.desc(),
                    ProviderValueSnapshot.ingested_at.desc(),
                    ProviderValueSnapshot.id.desc(),
                )
                .distinct(ProviderValueSnapshot.gift_id)
            )
        ).all()
        for snapshot, claim in latest_values:
            initial_stats[snapshot.gift_id].update(
                {
                    "previous_last_sale_date": claim.occurred_at.isoformat() if claim else None,
                    "previous_last_sale_price": str(snapshot.reported_sale_quote_minor)
                    if snapshot.reported_sale_quote_minor is not None
                    else None,
                    "previous_last_sale_currency": snapshot.currency,
                }
            )
    attempts = dict(
        (
            await session.execute(
                select(ValueInfoAttempt.gift_id, func.max(ValueInfoAttempt.observed_at))
                .where(
                    ValueInfoAttempt.gift_id.in_(ids),
                    ValueInfoAttempt.observed_at <= at,
                    ValueInfoAttempt.ingested_at <= at,
                )
                .group_by(ValueInfoAttempt.gift_id)
            )
        ).all()
    )
    # Failures are append-only operational events; exponential backoff survives restart.
    failures = (
        (
            await session.execute(
                select(SystemEvent)
                .where(
                    SystemEvent.kind == "value_info_target_failure",
                    SystemEvent.source == "telegram",
                    SystemEvent.observed_at > at - timedelta(days=3),
                    SystemEvent.observed_at <= at,
                    SystemEvent.ingested_at <= at,
                )
                .order_by(SystemEvent.observed_at.desc())
                .limit(capacity * 4)
            )
        )
        .scalars()
        .all()
    )
    failure_counts: dict[str, int] = {}
    polls_by_string = {str(key): timestamp for key, timestamp in polls.items()}
    for failure in failures:
        gid = failure.details.get("gift_id")
        prior_poll = polls_by_string.get(gid) if isinstance(gid, str) else None
        if isinstance(gid, str) and (prior_poll is None or failure.observed_at > prior_poll):
            failure_counts[gid] = failure_counts.get(gid, 0) + 1
    first_seen = dict(
        (
            await session.execute(
                select(Listing.id, func.min(ListingSnapshot.observed_at))
                .join(ListingSnapshot, ListingSnapshot.listing_id == Listing.id)
                .where(
                    Listing.gift_id.in_(ids),
                    ListingSnapshot.observed_at <= at,
                    ListingSnapshot.ingested_at <= at,
                )
                .group_by(Listing.id)
            )
        ).all()
    )
    recent_polls = select(
        ProviderValueSnapshot.gift_id,
        func.max(ProviderValueSnapshot.observed_at).label("last_poll"),
    )
    recent_polls = recent_polls.where(
        ProviderValueSnapshot.gift_id.in_(ids),
        ProviderValueSnapshot.observed_at <= at,
        ProviderValueSnapshot.ingested_at <= at,
    )
    recent_polls_table = recent_polls.group_by(ProviderValueSnapshot.gift_id).subquery()
    price_ranges = (
        await session.execute(
            select(
                Listing.id,
                ListingSnapshot.currency,
                func.min(ListingSnapshot.price),
                func.max(ListingSnapshot.price),
            )
            .join(ListingSnapshot, ListingSnapshot.listing_id == Listing.id)
            .outerjoin(recent_polls_table, recent_polls_table.c.gift_id == Listing.gift_id)
            .where(
                Listing.gift_id.in_(ids),
                ListingSnapshot.observed_at <= at,
                ListingSnapshot.ingested_at <= at,
                ListingSnapshot.status == "listed",
                ListingSnapshot.observed_at
                >= func.coalesce(recent_polls_table.c.last_poll, at - timedelta(hours=1)),
            )
            .group_by(Listing.id, ListingSnapshot.currency)
        )
    ).all()
    repriced_ids = {(key, currency) for key, currency, low, high in price_ranges if low != high}
    ranked = (
        select(
            ListingSnapshot.id.label("snapshot_id"),
            ListingSnapshot.listing_id,
            ListingSnapshot.status,
            ListingSnapshot.price,
            ListingSnapshot.currency,
            ListingSnapshot.observed_at,
            ListingSnapshot.run_id,
            Listing.gift_id,
            Listing.source,
            Listing.collection_id,
            func.row_number()
            .over(
                partition_by=(ListingSnapshot.listing_id, ListingSnapshot.currency),
                order_by=ListingSnapshot.observed_at.desc(),
            )
            .label("rank"),
        )
        .join(Listing, Listing.id == ListingSnapshot.listing_id)
        .where(
            Listing.gift_id.in_(ids),
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
        )
        .subquery()
    )
    listing_rows = (
        (
            await session.execute(
                select(ranked)
                .where(ranked.c.rank <= 2)
                .order_by(ranked.c.observed_at.desc())
                .limit(capacity * 12)
            )
        )
        .mappings()
        .all()
    )
    run_ids = [r["run_id"] for r in listing_rows]
    scans = (
        await session.execute(
            select(
                CollectionSnapshot.run_id,
                CollectionSnapshot.source,
                CollectionSnapshot.collection_id,
                CollectionSnapshot.currency,
                CollectionSnapshot.complete,
            ).where(
                CollectionSnapshot.run_id.in_(run_ids),
                CollectionSnapshot.observed_at <= at,
                CollectionSnapshot.ingested_at <= at,
            )
        )
    ).all()
    complete_runs = {tuple(row[:4]) for row in scans if row.complete}
    partial_runs = {tuple(row[:4]) for row in scans if not row.complete}
    attrs = (
        (
            await session.execute(
                select(GiftAttribute)
                .where(
                    GiftAttribute.gift_id.in_(ids),
                    GiftAttribute.observed_at <= at,
                    GiftAttribute.ingested_at <= at,
                )
                .order_by(GiftAttribute.observed_at.desc())
                .limit(capacity * 12)
            )
        )
        .scalars()
        .all()
    )
    attribute_keys: dict = {}
    for item in attrs:
        attribute_keys.setdefault(
            (item.gift_id, item.kind),
            (
                item.source_id,
                "rare"
                if item.rarity_permille is not None and item.rarity_permille < 10
                else "ordinary_or_unknown",
            ),
        )
    owners = (
        (
            await session.execute(
                select(OwnerObservation)
                .where(
                    OwnerObservation.gift_id.in_(ids),
                    OwnerObservation.owner_changed.is_(True),
                    OwnerObservation.observed_at <= at,
                    OwnerObservation.ingested_at <= at,
                )
                .order_by(OwnerObservation.observed_at.desc())
                .limit(capacity)
            )
        )
        .scalars()
        .all()
    )
    changed_owner = {r.gift_id: r.observed_at for r in owners}
    strong = (
        await session.execute(
            select(Signal, Listing.gift_id)
            .join(Listing, Listing.id == Signal.listing_id)
            .where(Listing.gift_id.in_(ids), Signal.observed_at <= at, Signal.ingested_at <= at)
            .order_by(Signal.observed_at.desc())
            .limit(capacity)
        )
    ).all()
    strong_ids = set()
    strong_times: dict = {}
    for signal, gift_id in strong:
        score = (signal.decomposition.get("opportunity_score") or {}).get("value")
        try:
            if (
                score is not None
                and Decimal(str(score)) >= 80
                and (
                    signal.observed_at >= at - timedelta(minutes=15)
                    and (polls.get(gift_id) is None or signal.observed_at > polls[gift_id])
                )
            ):
                strong_ids.add(gift_id)
                strong_times[gift_id] = max(
                    strong_times.get(gift_id, signal.observed_at), signal.observed_at
                )
        except (ValueError, ArithmeticError):
            continue
    counts = dict(
        (
            await session.execute(
                select(Gift.collection_id, func.count(OfficialSaleEvidence.id))
                .join(OfficialSaleEvidence, OfficialSaleEvidence.gift_id == Gift.id)
                .where(
                    OfficialSaleEvidence.observed_at <= at, OfficialSaleEvidence.ingested_at <= at
                )
                .group_by(Gift.collection_id)
            )
        ).all()
    )
    research = {}
    if settings is not None:
        from app.identity.repository import IdentityCapacityError
        from app.value_info.research_targets import research_targets

        try:
            research = await research_targets(session, at, ids, settings, capacity)
        except IdentityCapacityError:
            session.add(
                SystemEvent(
                    kind="value_info_research_unavailable",
                    source="telegram",
                    observed_at=at,
                    details={
                        "error_code": "identity_capacity_exceeded",
                        "baseline_selection_continues": True,
                    },
                )
            )
    by_gift: dict = {}
    for row in listing_rows:
        by_gift.setdefault(row["gift_id"], []).append(row)
    candidates = []
    for target in base:
        prior = polls.get(target.gift_id)
        last_attempt = attempts.get(target.gift_id)
        failures_for_target = failure_counts.get(str(target.gift_id), 0)
        backoff_seconds = min(6 * 3600, 600 * 2 ** min(6, failures_for_target - 1))
        minimum_gap = backoff_seconds if failures_for_target else 300
        if last_attempt and (at - last_attempt).total_seconds() < minimum_gap:
            continue
        rows = by_gift.get(target.gift_id, [])
        latest = rows[0] if rows else None
        reasons = []
        event_key = "baseline_rotation"
        event_at = prior or min(
            (first_seen[r["listing_id"]] for r in rows if r["listing_id"] in first_seen), default=at
        )
        if latest:
            event_key = ":".join(
                str(latest[k]) for k in ("listing_id", "currency", "status", "price")
            )
        priority = 60 if prior is None else 10
        if prior is None:
            reasons.append("bounded_historical_bootstrap")
        if latest and (prior is None or latest["observed_at"] > prior):
            previous = next(
                (
                    r
                    for r in rows
                    if r["listing_id"] == latest["listing_id"]
                    and r["currency"] == latest["currency"]
                    and r["rank"] == 2
                ),
                None,
            )
            if (prior is None or first_seen.get(latest["listing_id"], at) > prior) and latest[
                "status"
            ] == "listed":
                priority, reasons = 85, reasons + ["new_observed_listing"]
            if latest["status"] == "listed" and (
                (latest["listing_id"], latest["currency"]) in repriced_ids
                or previous
                and latest["price"] != previous["price"]
            ):
                old_price = previous["price"] if previous else latest["price"]
                priority = (
                    reprice_priority(old_price, latest["price"]) if settings is not None else 90
                )
                reasons += ["observed_reprice"]
                event_at = latest["observed_at"]
            elif verified_complete_disappearance(latest, complete_runs, partial_runs):
                priority, reasons = 95, reasons + ["verified_complete_disappearance_not_sale"]
                event_at = latest["observed_at"]
        if target.gift_id in strong_ids:
            priority, reasons = 92, reasons + ["strong_stored_signal"]
            event_key += ":signal:" + strong_times[target.gift_id].isoformat()
            event_at = max(event_at, strong_times[target.gift_id])
        owner_at = changed_owner.get(target.gift_id)
        if owner_at and (prior is None or owner_at > prior):
            priority, reasons = 94, reasons + ["owner_changed_corroboration_only"]
            event_key += ":owner:" + owner_at.isoformat()
            event_at = max(event_at, owner_at)
        if counts.get(target.collection_id, 0) < 3:
            priority += 2
            reasons.append("cohort_sale_evidence_sparse")
        # Stable stale observations are kept low priority, never mass disappearance.
        if latest and (at - latest["observed_at"]).total_seconds() > 900:
            priority = min(priority, 20)
            reasons.append("stale_listing_low_priority")
        if target.gift_id in research:
            research_priority, research_reasons = research[target.gift_id]
            priority = max(priority, research_priority)
            reasons.extend(research_reasons)
            event_key += ":research:" + ":".join(research_reasons)
            event_at = at
        state = states.get(target.gift_id)
        if state is not None:
            pending_until = state.details.get("pending_confirmation_expires_at")
            if pending_until and datetime.fromisoformat(pending_until) > at:
                priority = max(priority, 94)
                reasons.append("pending_sale_evidence_corroboration_only")
            pending_event_at = state.details.get("pending_event_observed_at")
            if pending_until and datetime.fromisoformat(pending_until) > at and pending_event_at:
                event_key += ":pending:" + pending_event_at
                event_at = max(event_at, datetime.fromisoformat(pending_event_at))
        event_at, new_event = semantic_event_clock(
            event_key, event_at, state.details if state else {}
        )
        if state is not None and at < state.next_due_at and not new_event:
            continue
        unchanged = int(state.details.get("unchanged_checks", 0)) if state and not new_event else 0
        if settings is not None:
            priority = decayed_priority(
                priority,
                unchanged,
                at - event_at,
                getattr(settings, "telegram_value_info_priority_decay_seconds", 3600),
            )
        if unchanged or at - event_at >= timedelta(
            seconds=getattr(settings, "telegram_value_info_priority_decay_seconds", 3600)
        ):
            reasons.append("stable_priority_decay")
        attr_key = tuple(
            str(attribute_keys.get((target.gift_id, k), ("unknown", "unknown")))
            for k in ("model", "backdrop", "symbol")
        )
        stratum = (
            target.collection_id or "unknown",
            *attr_key,
            latest["source"] if latest else "unknown",
            latest["currency"] if latest else "unknown",
            price_bin(latest["price"] if latest else None),
        )
        candidates.append(
            WatchCandidate(
                target,
                priority,
                tuple(reasons),
                last_attempt,
                prior,
                stratum,
                min(
                    (first_seen[r["listing_id"]] for r in rows if r["listing_id"] in first_seen),
                    default=None,
                ),
                event_key,
                event_at,
            )
        )
    # Count allocated targets, not RPCs: an owner/value pair and RPC retries consume
    # one selection slot. Persisted attempts preserve the alternating stream across
    # process restarts and budget-limited batches of only one gift.
    allocations = (
        select(ValueInfoAttempt.run_id, ValueInfoAttempt.gift_id)
        .where(ValueInfoAttempt.observed_at <= at, ValueInfoAttempt.ingested_at <= at)
        .distinct()
        .subquery()
    )
    allocation_index = await session.scalar(select(func.count()).select_from(allocations)) or 0
    coverage_rows = (
        await session.execute(
            select(Gift.collection_id, func.count(func.distinct(ProviderValueSnapshot.gift_id)))
            .join(ProviderValueSnapshot, ProviderValueSnapshot.gift_id == Gift.id)
            .where(ProviderValueSnapshot.observed_at <= at, ProviderValueSnapshot.ingested_at <= at)
            .group_by(Gift.collection_id)
        )
    ).all()
    lane_details: dict = {}
    selected = choose(
        candidates,
        limit,
        allocation_index=allocation_index,
        cohort_coverage={collection or "unknown": count for collection, count in coverage_rows},
        quotas=(
            getattr(settings, "telegram_value_info_high_quota", 2),
            getattr(settings, "telegram_value_info_repeat_quota", 1),
            getattr(settings, "telegram_value_info_explore_quota", 1),
        )
        if settings is not None
        else None,
        lane_details=lane_details,
    )
    if settings is not None:
        from app.value_info.state import record_selection

        chosen = {t.gift_id for t in selected}
        for candidate in candidates:
            rows = by_gift.get(candidate.target.gift_id, [])
            latest = rows[0] if rows else None
            await record_selection(
                session,
                candidate,
                at,
                latest,
                complete_runs,
                partial_runs,
                selected=candidate.target.gift_id in chosen,
                state=states.get(candidate.target.gift_id),
                state_loaded=True,
                initial_stats=initial_stats.get(candidate.target.gift_id),
                allocation=lane_details.get(candidate.target.gift_id),
            )
    return selected


def quota_cycle(quotas: tuple[int, int, int]) -> tuple[str, ...]:
    if any(q < 1 or q > 100 for q in quotas):
        raise ValueError("All watcher quotas must be in 1..100")
    lanes = ("high", "repeat", "explore")
    return tuple(
        lane
        for index in range(max(quotas))
        for lane, quota in zip(lanes, quotas, strict=True)
        if index < quota
    )


def decayed_priority(
    priority: int, unchanged_checks: int, age: timedelta, decay_seconds: int
) -> int:
    steps = max(0, unchanged_checks) + max(0, int(age.total_seconds()) // max(300, decay_seconds))
    return max(10, priority - min(80, steps * 15))


def semantic_event_clock(event_key: str, event_at: datetime, prior: dict) -> tuple[datetime, bool]:
    previous = prior.get("priority_event_at")
    if prior.get("priority_event_key") == event_key and previous:
        return datetime.fromisoformat(previous), False
    return event_at, True


def reprice_priority(old_price: Decimal | None, new_price: Decimal | None) -> int:
    from app.analytics.models import Policy

    if old_price is not None and new_price is not None and old_price > 0:
        if abs(new_price - old_price) / old_price >= Policy().anomaly_discount_fraction:
            return 90
    return 85
