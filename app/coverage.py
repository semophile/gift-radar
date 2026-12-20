"""Knowledge-clock coverage: historical catalog and fresh active inventory are separate."""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import text

from app.config import Settings
from app.domain import utcnow
from app.status_cache import StatusCache
from app.value_info.priority import verified_complete_disappearance
from app.value_info.repository import hourly_budget_used


def percent(numerator: int, denominator: int):
    return Decimal(numerator) * 100 / denominator if denominator else None


def counts(ids: set, polls: dict, active: set, strong: set, repriced: set, missing: set) -> dict:
    covered = ids & polls.keys()
    repeat = {g for g in covered if polls[g]["checks"] >= 2}
    high = (strong | repriced | missing) & ids
    result = {
        "total_verified_gifts": len(ids),
        "valueinfo_baseline_obtained": len(covered),
        "checked_at_least_once": len(covered),
        "checked_at_least_twice": len(repeat),
        "active_listing_gifts": len(ids & active),
        "active_listing_gifts_with_valueinfo": len(ids & active & covered),
        "strong_signal_gifts": len(ids & strong),
        "strong_signal_gifts_covered": len(ids & strong & covered),
        "recently_repriced_gifts": len(ids & repriced),
        "recently_repriced_gifts_covered": len(ids & repriced & covered),
        "complete_disappearance_candidates": len(ids & missing),
        "complete_disappearance_candidates_checked": len(ids & missing & covered),
        "high_priority_coverage_percent": percent(len(high & covered), len(high)),
        "broad_market_rotation_coverage_percent": percent(len(covered), len(ids)),
        "active_listing_coverage_percent": percent(len(active & covered & ids), len(active & ids)),
        "repeat_check_coverage_percent": percent(len(repeat), len(ids)),
    }
    for hours in (1, 6, 24):
        result[f"checked_after_{hours}h"] = sum(
            (polls[g]["last"] - polls[g]["first"]).total_seconds() >= hours * 3600 for g in covered
        )
    return result


async def read_coverage(session, at: datetime, cfg: Settings) -> dict:
    from app.coverage_summary import summary

    return await summary(session, at, cfg)


async def _read_coverage_reference(session, at: datetime, cfg: Settings) -> dict:
    # Rank by listing AND currency. Current mutable active flags never enter as-of reads.
    rows = (
        (
            await session.execute(
                text("""
        SELECT l.gift_id,l.source,l.collection_id,s.listing_id,s.currency,s.price,s.status,
                 s.run_id,s.observed_at,s.rn,s.prior_price,s.prior_status,
                 c.name AS collection_name
          FROM listings l
          JOIN gifts g ON g.id=l.gift_id JOIN collections c ON c.id=l.collection_id
          CROSS JOIN LATERAL (
            SELECT recent.*,
              lead(price) OVER(ORDER BY observed_at DESC,ingested_at DESC,id DESC) prior_price,
              lead(status) OVER(ORDER BY observed_at DESC,ingested_at DESC,id DESC) prior_status,
              row_number() OVER(ORDER BY observed_at DESC,ingested_at DESC,id DESC) rn
            FROM (
              SELECT listing_id,currency,price,status,run_id,observed_at,ingested_at,id
              FROM listing_snapshots
              WHERE listing_id=l.id AND currency=l.currency
                AND observed_at<=:at AND ingested_at<=:at
              ORDER BY observed_at DESC,ingested_at DESC,id DESC LIMIT 2
            ) recent
          ) s
          WHERE g.collection_verified AND s.rn=1
          ORDER BY l.gift_id,l.source,s.currency,s.observed_at DESC
          LIMIT :capacity
    """),
                {"at": at, "capacity": cfg.identity_max_rows + 1},
            )
        )
        .mappings()
        .all()
    )
    if len(rows) > cfg.identity_max_rows:
        raise HTTPException(503, "coverage_capacity_exceeded_no_silent_sampling")
    polls = {
        r.gift_id: dict(r)
        for r in (
            await session.execute(
                text("""
        SELECT gift_id,count(DISTINCT observed_at) AS checks,min(observed_at) AS first,
               max(observed_at) AS last FROM provider_value_snapshots
        WHERE observed_at<=:at AND ingested_at<=:at GROUP BY gift_id
    """),
                {"at": at},
            )
        ).mappings()
    }
    # All-time source/currency membership is historical, not current availability.
    ids = {r["gift_id"] for r in rows}
    groups: dict[tuple, set] = defaultdict(set)
    scope_active: dict[tuple, set] = defaultdict(set)
    scope_missing: dict[tuple, set] = defaultdict(set)
    scope_repriced: dict[tuple, set] = defaultdict(set)
    by_collection: dict[tuple, set] = defaultdict(set)
    active: set = set()
    repriced: set = set()
    missing: set = set()
    scans = (
        await session.execute(
            text("""
        SELECT run_id,source,collection_id,currency,complete FROM collection_snapshots
        WHERE observed_at<=:at AND ingested_at<=:at
          AND run_id=ANY(CAST(:run_ids AS uuid[]))
    """),
            {"at": at, "run_ids": list({r["run_id"] for r in rows})},
        )
    ).all()
    complete_runs = {tuple(r[:4]) for r in scans if r.complete}
    partial_runs = {tuple(r[:4]) for r in scans if not r.complete}
    for r in rows:
        gid = r["gift_id"]
        group = (r["collection_id"], r["collection_name"], r["source"], r["currency"])
        groups[group].add(gid)
        by_collection[(r["collection_id"], r["collection_name"])].add(gid)
        if r["rn"] == 1:
            if (
                r["status"] == "listed"
                and (at - r["observed_at"]).total_seconds() <= cfg.analytics_stale_seconds
            ):
                active.add(gid)
                scope_active[group].add(gid)
            if verified_complete_disappearance(r, complete_runs, partial_runs):
                missing.add(gid)
                scope_missing[group].add(gid)
            if (
                r["prior_status"] == r["status"] == "listed"
                and r["prior_price"] != r["price"]
                and r["observed_at"] >= at - timedelta(hours=24)
            ):
                repriced.add(gid)
                scope_repriced[group].add(gid)
    strong = set()
    signal_rows = (
        await session.execute(
            text("""
        SELECT l.gift_id,s.decomposition FROM signals s JOIN listings l ON l.id=s.listing_id
        WHERE s.observed_at<=:at AND s.ingested_at<=:at AND s.observed_at>=:start
    """),
            {"at": at, "start": at - timedelta(seconds=cfg.analytics_stale_seconds)},
        )
    ).all()
    for gid, decomposition in signal_rows:
        value = (decomposition.get("opportunity_score") or {}).get("value")
        try:
            if value is not None and Decimal(str(value)) >= 80:
                strong.add(gid)
        except (ValueError, ArithmeticError):
            continue
    # Throughput counts newly obtained baselines, never repetitions as discovery.
    duration = 6 * 3600
    new_baselines = sum(p["first"] >= at - timedelta(seconds=duration) for p in polls.values())
    throughput = Decimal(new_baselines) / 6
    metrics = counts(ids, polls, active, strong, repriced, missing)
    target = int(Decimal(str(cfg.coverage_baseline_target_fraction)) * len(ids))
    return {
        "as_of": at,
        **metrics,
        "active_basis": "last_known_listed_observation_within_freshness_window_not_full_inventory",
        "freshness_seconds": cfg.analytics_stale_seconds,
        "baseline_throughput_per_hour_last_6h": throughput,
        "planning_targets": {
            "baseline_fraction": cfg.coverage_baseline_target_fraction,
            "repeat_fraction": cfg.coverage_repeat_target_fraction,
            "high_priority_fraction": cfg.coverage_high_priority_target_fraction,
            "active_listing_fraction": cfg.coverage_baseline_target_fraction,
            "same_gift_identity_target": "confirmed_multisource_coverage_not_guaranteed_overlap",
            "baseline_eta_hours_at_observed_throughput": Decimal(
                max(0, target - metrics["valueinfo_baseline_obtained"])
            )
            / throughput
            if throughput
            else None,
            "targets_are_not_edge_guarantees": True,
        },
        "collections": [
            {
                "collection_id": key[0],
                "collection": key[1],
                **counts(g, polls, active, strong, repriced, missing),
            }
            for key, g in sorted(by_collection.items())
        ],
        "source_currency_scopes": [
            {
                "collection_id": key[0],
                "collection": key[1],
                "source": key[2],
                "currency": key[3],
                **counts(
                    g, polls, scope_active[key], strong, scope_repriced[key], scope_missing[key]
                ),
            }
            for key, g in sorted(groups.items())
        ],
        "observations_are_not_sales": True,
        "complete_market": False,
        "high_priority_basis": "strong_signal_reprice_or_strict_complete_disappearance",
        "rotation_basis": "baseline_fraction_of_known_verified_gifts_not_current_inventory",
    }


async def queue_status(session, at: datetime, cfg: Settings, offset: int, limit: int):
    from sqlalchemy import select

    from app.value_info.state import WatchStateEvent

    rank = (
        select(WatchStateEvent.id)
        .where(WatchStateEvent.observed_at <= at, WatchStateEvent.ingested_at <= at)
        .distinct(WatchStateEvent.gift_id)
        .order_by(
            WatchStateEvent.gift_id,
            WatchStateEvent.observed_at.desc(),
            WatchStateEvent.ingested_at.desc(),
            WatchStateEvent.id.desc(),
        )
        .subquery()
    )
    events = (
        await session.scalars(
            select(WatchStateEvent)
            .join(rank, rank.c.id == WatchStateEvent.id)
            .order_by(WatchStateEvent.observed_at.desc(), WatchStateEvent.id.desc())
            .limit(cfg.identity_max_rows + 1)
        )
    ).all()
    if len(events) > cfg.identity_max_rows:
        raise HTTPException(503, "watcher_queue_capacity_exceeded")
    states: dict[str, dict] = {}
    for e in events:
        states.setdefault(str(e.gift_id), e.details)
    used = await hourly_budget_used(session, at)
    items = [{"gift_id": gid, **d} for gid, d in states.items()]
    next_times = [str(d["next_due_at"]) for d in items if d.get("next_due_at")]
    next_poll = max(at, datetime.fromisoformat(min(next_times))) if next_times else None
    if used >= cfg.telegram_value_info_hourly_rpc_budget:
        oldest = await session.scalar(
            text("""
            SELECT min(observed_at) FROM value_info_attempts
            WHERE observed_at<=:at AND ingested_at<=:at
              AND observed_at>:at - interval '1 hour'
        """),
            {"at": at},
        )
        if oldest:
            next_poll = max(next_poll or at, oldest + timedelta(hours=1))
    due = [
        d for d in items if d.get("next_due_at") and datetime.fromisoformat(d["next_due_at"]) <= at
    ]
    return {
        "as_of": at,
        "rpc_used": used,
        "hourly_limit": cfg.telegram_value_info_hourly_rpc_budget,
        "queue_size": len(items),
        "due_queue_size": len(due),
        "high_priority_queue": sum(d.get("priority_class") in ("P0", "P1") for d in due),
        "rotation_queue": sum(d.get("priority_class") in ("P2", "P3") for d in due),
        "oldest_due_item": min((d["next_due_at"] for d in due), default=None),
        "next_allowed_poll": next_poll,
        "next_allowed_poll_basis": "per_gift_due_global_budget_and_source_cooldown_also_apply",
        "items": items[offset : offset + limit],
        "offset": offset,
        "limit": limit,
        "total": len(items),
        "has_more": len(items) > offset + limit,
        "state": "budget_exhausted"
        if used >= cfg.telegram_value_info_hourly_rpc_budget
        else "waiting",
        "trading_enabled": False,
    }


async def errors(session, at: datetime):
    rows = (
        await session.execute(
            text("""
      SELECT source,kind,details,observed_at FROM system_events
      WHERE observed_at<=:at AND ingested_at<=:at
      AND (kind LIKE '%failure%' OR kind LIKE '%error%' OR kind LIKE '%conflict%')
      ORDER BY observed_at LIMIT 10001
    """),
            {"at": at},
        )
    ).all()
    grouped: dict[tuple, dict] = {}
    for source, kind, details, when in rows[:10000]:
        code = details.get("error_code", kind)
        if not isinstance(code, str) or not code.replace("_", "").isalnum():
            code = "unclassified_safe_error"
        scope = str(details.get("scope", details.get("collection_id", "source")))[:128]
        key = (source, scope, code)
        d = grouped.setdefault(
            key,
            {
                "source": source,
                "scope": scope,
                "error_code": code,
                "first_seen": when,
                "last_seen": when,
                "count": 0,
                "last_successful_state": None,
            },
        )
        d["count"] += 1
        d["last_seen"] = when
    runs = (
        await session.execute(
            text("""
      SELECT source,status,error_code,started_at,ended_at FROM collector_runs
      WHERE started_at<=:at ORDER BY started_at
    """),
            {"at": at},
        )
    ).all()
    success = {}
    for source, status, code, when, ended in runs:
        if ended and ended <= at and status in ("partial", "ok", "complete"):
            success[source] = {"status": status, "at": ended}
        if code and code not in {"incomplete_scan", "page_cap"}:
            key = (source, "source", code)
            d = grouped.setdefault(
                key,
                {
                    "source": source,
                    "scope": "source",
                    "error_code": code,
                    "first_seen": when,
                    "last_seen": when,
                    "count": 0,
                    "last_successful_state": None,
                },
            )
            d["count"] += 1
            d["last_seen"] = when
    for d in grouped.values():
        d["last_successful_state"] = success.get(d["source"])
    return {
        "items": list(grouped.values()),
        "events_truncated": len(rows) > 10000,
        "unrecorded_errors": "unknown",
        "credentials_excluded": True,
    }


def router(sessions, cfg: Settings):
    routes = APIRouter(tags=["read-only coverage and watcher"])
    coverage_cache = StatusCache(ttl_seconds=120, load_timeout_seconds=60, refresh_ahead_seconds=60)
    queue_cache = StatusCache(ttl_seconds=120, load_timeout_seconds=30, refresh_ahead_seconds=60)

    async def load_current_coverage(at):
        async with asyncio.timeout(60), sessions.begin() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await s.execute(text("SET LOCAL statement_timeout = '45000'"))
            return await read_coverage(s, at, cfg)

    async def load_monitor_queue(at):
        async with sessions.begin() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await s.execute(text("SET LOCAL statement_timeout = '25000'"))
            return await queue_status(s, at, cfg, 0, 1)

    def register(path, kind):
        async def read(
            as_of: AwareDatetime | None = None,
            offset: int = Query(default=0, ge=0),
            limit: int = Query(default=50, ge=1, le=200),
        ):
            at = as_of or utcnow()
            if at > utcnow():
                raise HTTPException(422, "future_as_of_not_supported")
            try:
                if as_of is None and kind == "queue" and offset == 0 and limit == 1:
                    return await queue_cache.get(load_monitor_queue)
                if as_of is None and kind in ("status", "collections"):
                    result = await coverage_cache.get(load_current_coverage)
                else:
                    async with asyncio.timeout(15), sessions.begin() as s:
                        await s.execute(
                            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                        )
                        await s.execute(text("SET LOCAL statement_timeout = '12000'"))
                        await s.execute(text("SET LOCAL work_mem = '64MB'"))
                        if kind == "queue":
                            return await queue_status(s, at, cfg, offset, limit)
                        result = (
                            await errors(s, at)
                            if kind == "errors"
                            else await read_coverage(s, at, cfg)
                        )
                if kind == "collections":
                    items = result.pop("collections")
                    return {
                        "as_of": result["as_of"],
                        **({"read_cache": result["read_cache"]} if "read_cache" in result else {}),
                        "items": items[offset : offset + limit],
                        "total": len(items),
                        "offset": offset,
                        "limit": limit,
                        "has_more": len(items) > offset + limit,
                    }
                for key in ("collections", "source_currency_scopes", "items"):
                    if key in result:
                        items = result[key]
                        result[key] = items[offset : offset + limit]
                        result[key + "_total"] = len(items)
                        result[key + "_has_more"] = len(items) > offset + limit
                return {**result, "offset": offset, "limit": limit}
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(503, "coverage_read_unavailable") from None

        routes.add_api_route(path, read, methods=["GET"], name=path.replace("/", "_"))

    for path, kind in (
        ("/coverage/status", "status"),
        ("/coverage/collections", "collections"),
        ("/coverage/watcher-queue", "queue"),
        ("/sales/watcher-status", "queue"),
        ("/coverage/errors", "errors"),
    ):
        register(path, kind)
    return routes
