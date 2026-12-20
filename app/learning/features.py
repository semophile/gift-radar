"""Causal features and matured labels. Missing quotes are never sale labels."""

import math
import unicodedata
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from statistics import median
from typing import Literal, cast

from app.analytics.engine import View
from app.analytics.models import (
    ALL_SOURCES,
    AnalyticsCapacityError,
    Dataset,
    QuoteFact,
    available_at,
)
from app.analytics.robust import quantile, screen
from app.learning.models import Cohort, Example, Frame, LearningPolicy

D = Decimal
FEATURE_NAMES = (
    "kind",
    "labels",
    "log_ask",
    "relative_iqr",
    "log_unique_gifts",
    "freshness_fraction",
    "source_skew_fraction",
    "partial",
    "source_coverage",
    "rarity_fraction",
    "portals_share",
    "tonnel_share",
    "telegram_share",
    "getgems_share",
    "portals_log_relative_ask",
    "tonnel_log_relative_ask",
    "telegram_log_relative_ask",
    "getgems_log_relative_ask",
)


def label(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def frames(
    data: Dataset,
    collection_id: str,
    currency,
    at: datetime,
    policy: LearningPolicy,
) -> tuple[dict[str, Frame], Counter]:
    view = View(data, collection_id, currency, at, policy.analytics)
    diagnostics: Counter = Counter()
    candidates = [q for q in view.fresh if view.verified(q) and q.price and q.price > 0]
    diagnostics["stale_or_unverified_or_zero_asks"] = len(view.quotes) - len(candidates)
    identities: dict[tuple[str, str], set[str]] = defaultdict(set)
    for q in candidates:
        for kind, attribute in view.attrs[q.listing_id].items():
            identities[q.gift_id, kind].add(label(attribute.name))
    conflicts = {gift for (gift, _), names in identities.items() if len(names) > 1}
    diagnostics["attribute_conflicting_gifts"] = len(conflicts)
    groups: dict[str, list[QuoteFact]] = defaultdict(list)
    cohorts: dict[str, Cohort] = {}
    for q in candidates:
        if q.gift_id in conflicts:
            continue
        attrs = view.attrs[q.listing_id]
        keys = [Cohort(kind="collection")]
        for kind in ("model", "backdrop", "symbol"):
            if kind in attrs:
                keys.append(
                    Cohort(
                        kind=cast(Literal["model", "backdrop", "symbol"], kind),
                        labels=(label(attrs[kind].name),),
                    )
                )
        if all(kind in attrs for kind in ("model", "backdrop", "symbol")):
            keys.append(
                Cohort(
                    kind="attributes",
                    labels=tuple(label(attrs[k].name) for k in ("model", "backdrop", "symbol")),
                )
            )
        for cohort in keys:
            groups[cohort.key].append(q)
            cohorts[cohort.key] = cohort
    # Unique attribute combinations with too few gifts cannot produce frames.
    # Exclude those before the capacity guard so expanding verified coverage
    # does not block otherwise valid collection/model cohorts.
    eligible = {
        key: quotes
        for key, quotes in groups.items()
        if len({q.gift_id for q in quotes}) >= policy.minimum_cohort_gifts
    }
    diagnostics["small_cohorts"] += len(groups) - len(eligible)
    groups = eligible
    if len(groups) > policy.max_cohorts:
        raise AnalyticsCapacityError("learning_cohort_capacity_exceeded")
    result = {}
    for key, quotes in sorted(groups.items()):
        screened = screen(quotes, policy.analytics)
        diagnostics["outlier_annotations"] += len(screened.outliers)
        if not screened.reliable:
            diagnostics["ambiguous_cohort"] += 1
            continue
        unique: dict[str, QuoteFact] = {}
        for q in screened.inliers:
            old = unique.get(q.gift_id)
            if old is None or (q.price, q.source, q.source_listing_id) < (
                old.price,
                old.source,
                old.source_listing_id,
            ):
                unique[q.gift_id] = q
        retained = list(unique.values())
        if len(retained) < policy.minimum_cohort_gifts:
            diagnostics["small_cohorts"] += 1
            continue
        values = [q.price for q in retained if q.price is not None]
        center = median(values)
        if center <= 0:
            continue
        sources = tuple(sorted({q.source for q in screened.inliers}))
        partial = any(s not in view.scans or not view.scans[s].complete for s in sources)
        expected = len(view.sources) if currency == "TON" else 1
        rarity = [
            a.rarity_permille
            for q in retained
            for a in view.attrs[q.listing_id].values()
            if a.rarity_permille is not None
        ]
        features: list[str | float] = [
            cohorts[key].kind,
            key,
            math.log(float(center)),
            float((quantile(values, D(".75")) - quantile(values, D(".25"))) / center),
            math.log1p(len(retained)),
            float(median([view.age(q) for q in retained])) / policy.analytics.stale_after_seconds,
            (
                max(q.observed_at for q in retained) - min(q.observed_at for q in retained)
            ).total_seconds()
            / policy.analytics.max_source_skew_seconds,
            float(partial),
            len(sources) / expected,
            float(median(rarity)) / 1000 if rarity else -1.0,
        ]
        features.extend(
            sum(q.source == s for q in screened.inliers) / len(screened.inliers)
            for s in ALL_SOURCES
        )
        for source in ALL_SOURCES:
            source_values = [
                q.price for q in screened.inliers if q.source == source and q.price is not None
            ]
            features.append(
                math.log(float(median(source_values) / center)) if source_values else -999.0
            )
        result[key] = Frame(
            collection_id=collection_id,
            currency=currency,
            cohort=cohorts[key],
            as_of=at,
            median=center,
            low=quantile(values, D(".1")),
            high=quantile(values, D(".9")),
            features=tuple(features),
            confidence=view.confidence(list(screened.inliers), True).score,
            unique_gifts=len(retained),
            sources=sources,
            partial=partial,
            snapshot_ids=tuple(sorted(q.snapshot_id or q.listing_id for q in screened.inliers)),
            run_ids=tuple(sorted({q.run_id for q in screened.inliers})),
            latest_observed_at=max(q.observed_at for q in screened.inliers),
            outlier_count=len(screened.outliers),
            excluded_snapshot_ids=tuple(
                sorted(
                    q.snapshot_id or q.listing_id
                    for q in quotes
                    if q.listing_id in {o.listing_id for o in screened.outliers}
                )
            ),
        )
    return result, diagnostics


def future_label(frame: Frame, future: Frame | None) -> tuple[bool, str | None]:
    if future is None:
        return False, "future_cohort_unavailable_not_a_sale"
    if future.latest_observed_at <= frame.as_of:
        return False, "no_independent_future_observation"
    if not set(future.run_ids) - set(frame.run_ids):
        return False, "no_independent_future_collector_run"
    return True, None


def examples(
    data: Dataset,
    collection_id: str,
    currency,
    end: datetime,
    horizon: int,
    policy: LearningPolicy,
) -> tuple[tuple[Example, ...], dict[str, int | float | str]]:
    times = [
        available_at(q.observed_at, q.ingested_at)
        for q in data.quotes
        if q.collection_id == collection_id
        and q.currency == currency
        and available_at(q.observed_at, q.ingested_at) <= end
    ]
    if not times:
        return (), {"missing_history": 1}
    start = max(min(times), end - timedelta(days=policy.lookback_days))
    # Fixed UTC grid, independent of input ordering and of future gift arrival.
    first = math.ceil(start.timestamp() / policy.step_seconds) * policy.step_seconds
    count = max(0, int((end.timestamp() - horizon - first) // policy.step_seconds) + 1)
    if count > policy.max_ticks:
        raise AnalyticsCapacityError("learning_tick_capacity_exceeded")
    cache: dict[datetime, dict[str, Frame]] = {}
    diagnostics: Counter = Counter()

    def at(timestamp: datetime) -> dict[str, Frame]:
        if timestamp not in cache:
            cache[timestamp], stats = frames(data, collection_id, currency, timestamp, policy)
            diagnostics.update(stats)
        return cache[timestamp]

    rows = []
    for index in range(count):
        timestamp = datetime.fromtimestamp(first + index * policy.step_seconds, UTC)
        target = timestamp + timedelta(seconds=horizon)
        current, future = at(timestamp), at(target)
        for key, frame in sorted(current.items()):
            follow = future.get(key)
            valid, reason = future_label(frame, follow)
            if not valid or follow is None:
                diagnostics[reason] += 1
                continue
            # Equal total mass per time block; overlapping attribute cohorts aren't independent.
            weight = max(0.001, float(min(frame.confidence, follow.confidence))) / len(current)
            rows.append(
                Example(
                    frame=frame,
                    target_at=target,
                    label_available_at=target,
                    label=follow.median,
                    label_snapshot_ids=follow.snapshot_ids,
                    label_run_ids=follow.run_ids,
                    weight=weight,
                )
            )
            if len(rows) > policy.max_rows:
                raise AnalyticsCapacityError("learning_example_capacity_exceeded")
    diagnostics["matured_examples"] = len(rows)
    diagnostics["independent_feature_ticks"] = len({r.frame.as_of for r in rows})
    diagnostics["span_seconds"] = int((max(times) - min(times)).total_seconds())
    return tuple(rows), dict(diagnostics)
