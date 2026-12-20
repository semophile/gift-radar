"""Exact SQL coverage summaries; bounded result size, no listing sampling."""

from datetime import timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text


async def summary(session, at, cfg):
    # GROUPING SETS builds an exact catalog summary, not a sampled market. Its
    # hash tables need more than the OLTP default; scope memory to this transaction.
    await session.execute(text("SET LOCAL work_mem = '64MB'"))
    rows = (
        (
            await session.execute(
                text("""
    WITH latest AS MATERIALIZED (
      SELECT l.gift_id,l.source,l.collection_id,c.name collection_name,l.currency,
             s.price,s.status,s.observed_at,s.run_id,s.prior_price,s.prior_status
      FROM listings l JOIN gifts g ON g.id=l.gift_id
      JOIN collections c ON c.id=l.collection_id
      CROSS JOIN LATERAL (
        SELECT recent.*,
          lead(price) OVER(ORDER BY observed_at DESC,ingested_at DESC,id DESC) prior_price,
          lead(status) OVER(ORDER BY observed_at DESC,ingested_at DESC,id DESC) prior_status,
          row_number() OVER(ORDER BY observed_at DESC,ingested_at DESC,id DESC) rn
        FROM (SELECT price,status,observed_at,ingested_at,id,run_id
              FROM listing_snapshots WHERE listing_id=l.id AND currency=l.currency
                AND observed_at<=:at AND ingested_at<=:at
              ORDER BY observed_at DESC,ingested_at DESC,id DESC LIMIT 2) recent
      ) s WHERE g.collection_verified AND s.rn=1
    ), polls AS MATERIALIZED (
      SELECT gift_id,count(DISTINCT observed_at) checks,min(observed_at) first,
             max(observed_at) last FROM provider_value_snapshots
      WHERE observed_at<=:at AND ingested_at<=:at GROUP BY gift_id
    ), scans AS MATERIALIZED (
      SELECT run_id,source,collection_id,currency,bool_or(complete) full_scan,
             bool_or(NOT complete) partial_scan FROM collection_snapshots
      WHERE observed_at<=:at AND ingested_at<=:at
        AND run_id IN (SELECT run_id FROM latest)
      GROUP BY run_id,source,collection_id,currency
    ), strong AS MATERIALIZED (
      SELECT DISTINCT l.gift_id FROM signals s JOIN listings l ON l.id=s.listing_id
      WHERE s.observed_at<=:at AND s.ingested_at<=:at AND s.observed_at>=:fresh
      AND CASE WHEN (s.decomposition->'opportunity_score'->>'value') ~
        '^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][+-]?[0-9]{1,3})?$'
        AND length(s.decomposition->'opportunity_score'->>'value')<=128
        THEN (s.decomposition->'opportunity_score'->>'value')::numeric>=80 ELSE false END
    ), flags AS (
      SELECT l.*,p.checks,p.first,p.last,strong.gift_id IS NOT NULL strong,
        l.status='listed' AND l.observed_at>=:fresh active,
        l.status='listed' AND l.prior_status='listed'
          AND l.prior_price IS DISTINCT FROM l.price AND l.observed_at>=:day repriced,
        l.status='missing_unconfirmed' AND NOT coalesce(ex.partial_scan,false)
          AND (coalesce(ex.full_scan,false) OR
               (coalesce(em.full_scan,false) AND NOT coalesce(em.partial_scan,false))) missing
      FROM latest l LEFT JOIN polls p ON p.gift_id=l.gift_id
      LEFT JOIN strong ON strong.gift_id=l.gift_id
      LEFT JOIN scans ex ON ex.run_id=l.run_id AND ex.source=l.source
        AND ex.collection_id=l.collection_id AND ex.currency=l.currency
      LEFT JOIN scans em ON em.run_id=l.run_id AND em.source=l.source
        AND em.collection_id=l.collection_id AND em.currency='NONE'
    ), memberships AS (
      SELECT gift_id,collection_id,collection_name,source,currency,
        bool_or(active) active,bool_or(strong) strong,bool_or(repriced) repriced,
        bool_or(missing) missing,max(checks) checks,min(first) first,max(last) last
      FROM flags GROUP BY GROUPING SETS (
        (gift_id),(gift_id,collection_id,collection_name),
        (gift_id,collection_id,collection_name,source,currency))
    )
    SELECT collection_id,collection_name,source,currency,count(*) total_verified_gifts,
      count(*) FILTER(WHERE checks IS NOT NULL) valueinfo_baseline_obtained,
      count(*) FILTER(WHERE checks>=2) checked_at_least_twice,
      count(*) FILTER(WHERE active) active_listing_gifts,
      count(*) FILTER(WHERE active AND checks IS NOT NULL) active_listing_gifts_with_valueinfo,
      count(*) FILTER(WHERE strong) strong_signal_gifts,
      count(*) FILTER(WHERE strong AND checks IS NOT NULL) strong_signal_gifts_covered,
      count(*) FILTER(WHERE repriced) recently_repriced_gifts,
      count(*) FILTER(WHERE repriced AND checks IS NOT NULL) recently_repriced_gifts_covered,
      count(*) FILTER(WHERE missing) complete_disappearance_candidates,
      count(*) FILTER(WHERE missing AND checks IS NOT NULL)
        complete_disappearance_candidates_checked,
      count(*) FILTER(WHERE strong OR repriced OR missing) high_count,
      count(*) FILTER(WHERE (strong OR repriced OR missing) AND checks IS NOT NULL) high_covered,
      count(*) FILTER(WHERE last-first>=interval '1 hour') checked_after_1h,
      count(*) FILTER(WHERE last-first>=interval '6 hours') checked_after_6h,
      count(*) FILTER(WHERE last-first>=interval '24 hours') checked_after_24h,
      (SELECT count(*) FROM polls WHERE first>=:six_hours) new_baselines
    FROM memberships GROUP BY collection_id,collection_name,source,currency
    ORDER BY collection_id NULLS FIRST,source NULLS FIRST,currency NULLS FIRST
    LIMIT :capacity
    """),
                {
                    "at": at,
                    "fresh": at - timedelta(seconds=cfg.analytics_stale_seconds),
                    "day": at - timedelta(hours=24),
                    "six_hours": at - timedelta(hours=6),
                    "capacity": cfg.identity_max_rows * 3 + 1,
                },
            )
        )
        .mappings()
        .all()
    )
    if len(rows) > cfg.identity_max_rows * 3:
        raise HTTPException(503, "coverage_summary_capacity_exceeded_no_silent_sampling")

    def metrics(row):
        def fraction(a, b):
            return Decimal(a) * 100 / b if b else None

        result = {
            k: v
            for k, v in row.items()
            if k
            not in (
                "collection_id",
                "collection_name",
                "source",
                "currency",
                "high_count",
                "high_covered",
                "new_baselines",
            )
        }
        result.update(
            checked_at_least_once=row["valueinfo_baseline_obtained"],
            high_priority_coverage_percent=fraction(row["high_covered"], row["high_count"]),
            broad_market_rotation_coverage_percent=fraction(
                row["valueinfo_baseline_obtained"], row["total_verified_gifts"]
            ),
            active_listing_coverage_percent=fraction(
                row["active_listing_gifts_with_valueinfo"], row["active_listing_gifts"]
            ),
            repeat_check_coverage_percent=fraction(
                row["checked_at_least_twice"], row["total_verified_gifts"]
            ),
        )
        return result

    if rows:
        overall = next(r for r in rows if r["collection_id"] is None)
        total = metrics(overall)
        throughput = Decimal(overall["new_baselines"]) / 6
    else:
        from app.coverage import counts

        total = counts(set(), {}, set(), set(), set(), set())
        throughput = Decimal(0)
    target = int(
        Decimal(str(cfg.coverage_baseline_target_fraction)) * total["total_verified_gifts"]
    )
    return {
        "as_of": at,
        **total,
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
                max(0, target - total["valueinfo_baseline_obtained"])
            )
            / throughput
            if throughput
            else None,
            "targets_are_not_edge_guarantees": True,
        },
        "collections": [
            {"collection_id": r["collection_id"], "collection": r["collection_name"], **metrics(r)}
            for r in rows
            if r["collection_id"] is not None and r["source"] is None
        ],
        "source_currency_scopes": [
            {
                "collection_id": r["collection_id"],
                "collection": r["collection_name"],
                "source": r["source"],
                "currency": r["currency"],
                **metrics(r),
            }
            for r in rows
            if r["source"] is not None
        ],
        "observations_are_not_sales": True,
        "complete_market": False,
        "high_priority_basis": "strong_signal_reprice_or_strict_complete_disappearance",
        "rotation_basis": "baseline_fraction_of_known_verified_gifts_not_current_inventory",
    }
