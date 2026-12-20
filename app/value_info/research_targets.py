"""Read-only identity/comparable research inputs to watcher priority, never trading."""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select

from app.analytics.models import Policy
from app.identity.engine import CONFIRMED, Ask, comparable_levels, spreads
from app.identity.repository import asks
from app.models import Gift


def research_priorities(
    quotes: list[Ask],
    target_ids: set[UUID],
    at: datetime,
    stale_seconds: int,
    skew_seconds: int,
    min_samples: int,
    min_quality: Decimal,
    discount_threshold: Decimal,
) -> dict[UUID, tuple[int, tuple[str, ...]]]:
    fresh = [
        q
        for q in quotes
        if q.identity_status == CONFIRMED
        and q.observed_at <= at
        and q.ingested_at <= at
        and (at - q.observed_at).total_seconds() <= stale_seconds
        and q.currency in {"TON", "XTR"}
        and q.price > 0
    ]
    output: dict[UUID, tuple[int, tuple[str, ...]]] = {}
    for spread in spreads(fresh, at, stale_seconds, skew_seconds):
        gift_id = UUID(spread["canonical_gift_id"])
        if (
            gift_id in target_ids
            and spread["status"] == "OBSERVED_SAME_GIFT_SPREAD"
            and Decimal(spread["raw_spread"]) > 0
        ):
            output[gift_id] = (85, ("canonical_same_gift_observed_spread_not_arbitrage",))
    cohorts: dict[tuple[str, str], list[Ask]] = defaultdict(list)
    for q in fresh:
        cohorts[q.collection_id, q.currency].append(q)
    seen = set()
    for target in sorted(fresh, key=lambda q: (str(q.gift_id), q.currency, q.price, q.source)):
        if target.gift_id not in target_ids or (target.gift_id, target.currency) in seen:
            continue
        seen.add((target.gift_id, target.currency))
        levels = comparable_levels(
            target, cohorts[target.collection_id, target.currency], at, stale_seconds, skew_seconds
        )
        usable = [
            level
            for level in levels
            if level["level"] in {"B", "C", "D", "E"}
            and level["sample_size"] >= min_samples
            and Decimal(level["quality_score"]) >= min_quality
            and level["cross_source_skew_seconds"] is not None
            and level["cross_source_skew_seconds"] <= skew_seconds
            and level["median_ask_proxy"] is not None
        ]
        if not usable:
            continue
        level = usable[0]  # specificity is not blended across hierarchy levels
        center = Decimal(level["median_ask_proxy"])
        reasons = ["high_quality_comparable_candidate", "comparable_level_" + level["level"]]
        if center > 0 and (center - target.price) / center >= discount_threshold:
            reasons.append("low_ask_vs_high_quality_comparable")
        previous_priority, previous_reasons = output.get(target.gift_id, (0, ()))
        output[target.gift_id] = (max(previous_priority, 80), previous_reasons + tuple(reasons))
    return output


async def research_targets(session, at, target_ids, settings, capacity):
    collections = (
        await session.scalars(select(Gift.collection_id).where(Gift.id.in_(target_ids)).distinct())
    ).all()
    quotes = []
    for collection in collections:
        quotes.extend(
            await asks(
                session,
                at,
                collection_id=collection,
                fresh_since=at - timedelta(seconds=settings.analytics_stale_seconds),
            )
        )
    eligible = [
        q
        for q in quotes
        if q.identity_status == CONFIRMED
        and q.observed_at <= at
        and q.ingested_at <= at
        and (at - q.observed_at).total_seconds() <= settings.analytics_stale_seconds
    ]
    cap = min(2000, capacity)
    eligible = sorted(
        eligible,
        key=lambda q: (
            q.gift_id not in target_ids,
            -q.observed_at.timestamp(),
            str(q.gift_id),
            q.source,
            q.currency,
        ),
    )[:cap]
    return await asyncio.to_thread(
        research_priorities,
        eligible,
        set(target_ids),
        at,
        settings.analytics_stale_seconds,
        settings.analytics_max_skew_seconds,
        settings.analytics_min_comparables,
        Decimal(str(getattr(settings, "telegram_value_info_comparable_quality_min", "0.05"))),
        Policy().anomaly_discount_fraction,
    )
