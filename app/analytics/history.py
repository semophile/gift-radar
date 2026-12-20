"""Floor history and unannualized volatility of observed scan asks."""

from datetime import datetime, timedelta
from decimal import Decimal

from app.analytics.engine import View, measured, numeric, stddev, unknown
from app.analytics.models import (
    AnalyticsCapacityError,
    Confidence,
    Currency,
    Dataset,
    Filters,
    History,
    HistoryPoint,
    HistorySeries,
    Policy,
    WindowMetrics,
    available_at,
)


def history(
    data: Dataset,
    collection_id: str,
    currency: Currency,
    at: datetime,
    start: datetime,
    policy: Policy,
    filters: Filters,
    limit: int = 500,
    windows: tuple[int, ...] = (3600, 21600, 86400),
) -> History:
    if start > at:
        raise ValueError("invalid_history_range")
    series = []
    # Combined observed floor is a subset statistic, never a full-market index.
    sources = View(data, collection_id, currency, at, policy, filters).sources
    for source in (*sources, "combined"):
        scan_times = {
            available_at(scan.observed_at, scan.ingested_at)
            for scan in data.scans
            if (source == "combined" or scan.source == source)
            and scan.source in sources
            and scan.collection_id == collection_id
            and scan.currency in (currency, "NONE")
            and start <= available_at(scan.observed_at, scan.ingested_at) <= at
        }
        expiries = {
            quote.observed_at + timedelta(seconds=policy.stale_after_seconds, microseconds=1)
            for quote in data.quotes
            if (source == "combined" or quote.source == source)
            and quote.source in sources
            and quote.collection_id == collection_id
            and quote.currency == currency
            and available_at(quote.observed_at, quote.ingested_at) <= at
            and start
            <= quote.observed_at + timedelta(seconds=policy.stale_after_seconds, microseconds=1)
            <= at
        }
        observations = {
            available_at(q.observed_at, q.ingested_at)
            for q in data.quotes
            if (source == "combined" or q.source == source)
            and q.source in sources
            and q.collection_id == collection_id
            and q.currency == currency
            and start <= available_at(q.observed_at, q.ingested_at) <= at
        } | {
            q.identity_verified_at
            for q in data.quotes
            if (source == "combined" or q.source == source)
            and q.source in sources
            and q.collection_id == collection_id
            and q.currency == currency
            and available_at(q.observed_at, q.ingested_at) <= at
            and q.identity_verified_at is not None
            and start <= q.identity_verified_at <= at
        }
        attributes = (
            {
                available_at(a.observed_at, a.ingested_at)
                for a in data.attributes
                if (source == "combined" or a.source == source)
                and a.source in sources
                and start <= available_at(a.observed_at, a.ingested_at) <= at
            }
            if any((filters.model, filters.backdrop, filters.symbol))
            else set()
        )
        times = sorted({start, at} | scan_times | expiries | observations | attributes)
        if len(times) * (len(data.quotes) + len(data.attributes) + len(data.scans)) > 5_000_000:
            raise AnalyticsCapacityError("analytics_capacity_exceeded")
        points = []
        for timestamp in times:
            view = View(data, collection_id, currency, timestamp, policy, filters)
            quotes = [
                q
                for q in view.fresh
                if (source == "combined" or q.source == source) and view.verified(q)
            ]
            points.append(
                HistoryPoint(
                    at=timestamp,
                    origin="scan"
                    if timestamp in scan_times
                    else (
                        "observation"
                        if timestamp in observations
                        else (
                            "attribute"
                            if timestamp in attributes
                            else ("stale_expiry" if timestamp in expiries else "boundary")
                        )
                    ),
                    floor=view.floor(quotes, cross_market=source == "combined"),
                )
            )
        window_metrics = []
        current = points[-1].floor
        for seconds in windows:
            baseline_at = at - timedelta(seconds=seconds)
            baseline = unknown(currency, "window_outside_loaded_history", "floor_change_proxy")
            if baseline_at >= start:
                view = View(data, collection_id, currency, baseline_at, policy, filters)
                baseline = view.floor(
                    [
                        q
                        for q in view.fresh
                        if (source == "combined" or q.source == source) and view.verified(q)
                    ],
                    cross_market=source == "combined",
                )
            change = unknown(currency, "missing_window_endpoint", "floor_change_proxy")
            relative = unknown("fraction", "missing_window_endpoint", "floor_change_proxy")
            scans = [p for p in points if p.origin == "scan" and p.at >= baseline_at]
            valid = [p for p in scans if p.floor.value is not None]
            if baseline.value is not None and current.value is not None:
                quality = min(baseline.confidence.score, current.confidence.score)
                confidence = Confidence(
                    score=quality,
                    reasons=(
                        "endpoint_ask_change_proxy",
                        "cohort_composition_may_change",
                        "uncalibrated",
                    ),
                )
                change = measured(
                    numeric(current) - numeric(baseline), currency, "floor_change_proxy", confidence
                )
                if numeric(baseline) > 0:
                    relative = measured(
                        (numeric(current) - numeric(baseline)) / numeric(baseline),
                        "fraction",
                        "floor_change_proxy",
                        confidence,
                    )
                else:
                    relative = unknown("fraction", "zero_baseline", "floor_change_proxy")
            volatility = unknown(
                "fraction",
                "insufficient_scan_history",
                "unannualized_floor_return_volatility_proxy",
            )
            continuous = all(
                (right.at - left.at).total_seconds() <= policy.stale_after_seconds
                for left, right in zip(valid, valid[1:], strict=False)
            )
            if baseline_at < start:
                change = unknown(currency, "window_outside_loaded_history", "floor_change_proxy")
                relative = unknown(
                    "fraction", "window_outside_loaded_history", "floor_change_proxy"
                )
                volatility = unknown(
                    "fraction",
                    "window_outside_loaded_history",
                    "unannualized_floor_return_volatility_proxy",
                )
            elif baseline.value is None or current.value is None:
                volatility = unknown(
                    "fraction",
                    "missing_window_endpoint",
                    "unannualized_floor_return_volatility_proxy",
                )
            elif source == "combined":
                volatility = unknown(
                    "fraction",
                    "cross_market_timeline_not_atomic",
                    "unannualized_floor_return_volatility_proxy",
                )
            elif len(valid) >= 3:
                if len(valid) != len(scans) or not continuous:
                    volatility = unknown(
                        "fraction",
                        "discontinuous_scan_history",
                        "unannualized_floor_return_volatility_proxy",
                    )
                elif all(numeric(p.floor) > 0 for p in valid):
                    returns = [
                        (numeric(right.floor) - numeric(left.floor)) / numeric(left.floor)
                        for left, right in zip(valid, valid[1:], strict=False)
                    ]
                    quality = min(p.floor.confidence.score for p in valid)
                    quality *= min(Decimal(len(returns)) / policy.sample_target, Decimal(1))
                    volatility = measured(
                        stddev(returns, sample=True),
                        "fraction",
                        "unannualized_floor_return_volatility_proxy",
                        Confidence(
                            score=quality,
                            reasons=(
                                "irregular_scan_spacing",
                                "cohort_composition_may_change",
                                "uncalibrated_quality_score",
                            ),
                        ),
                    )
                else:
                    volatility = unknown(
                        "fraction", "zero_baseline", "unannualized_floor_return_volatility_proxy"
                    )
            window_metrics.append(
                WindowMetrics(
                    seconds=seconds,
                    baseline_at=baseline_at,
                    price_change=change,
                    relative_change=relative,
                    volatility_proxy=volatility,
                    observed_scan_count=len(scans),
                )
            )
        series.append(
            HistorySeries(
                source=source,
                points=tuple(points[-limit:]),
                points_available=len(points),
                truncated=len(points) > limit,
                windows=tuple(window_metrics),
            )
        )
    return History(
        version=policy.version,
        as_of=at,
        start=start,
        collection_id=collection_id,
        currency=currency,
        filters=filters,
        policy=policy,
        series=tuple(series),
    )
