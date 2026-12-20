"""Bounded DB-only before/after and causal replay; never persists market decisions."""

import argparse
import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import select, text

from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.flip.storage import FlipArtifact
from app.getgems_flow import service
from app.getgems_flow.metrics import DecisionPolicy, decide
from app.models import MarketplaceCheckpoint, MarketplaceEvidence


async def run(output):
    cfg = Settings()
    engine, sessions = database(cfg)
    at = utcnow()
    try:
        async with sessions.begin() as s:
            await s.execute(text("SET TRANSACTION READ ONLY"))
            await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
            keys = [
                "decision_context_version",
                "source_asset_id",
                "source_collection_id",
                "knowledge_cutoff",
                "calibration_artifact_id",
                "source_evidence_ids",
                "context",
                "evaluation",
                "comparables",
                "opportunity",
                "controls",
                "control_status",
                "reasons",
            ]
            records = (
                (
                    await s.execute(
                        select(FlipArtifact.id, *[FlipArtifact.payload[k].label(k) for k in keys])
                        .where(
                            FlipArtifact.kind == "decision",
                            FlipArtifact.observed_at >= at - timedelta(minutes=20),
                            FlipArtifact.observed_at <= at,
                            FlipArtifact.ingested_at <= at,
                        )
                        .order_by(
                            FlipArtifact.observed_at.desc(),
                            FlipArtifact.ingested_at.desc(),
                            FlipArtifact.id.desc(),
                        )
                        .limit(1000)
                    )
                )
                .mappings()
                .all()
            )
            rows = [SimpleNamespace(id=r["id"], payload={k: r[k] for k in keys}) for r in records]

            state = await s.get(MarketplaceCheckpoint, ("getgems", "liquidity"))
        before = [
            r
            for r in rows
            if r.payload.get("decision_context_version") == "getgems-context-controls-v2"
        ]
        after = [
            r
            for r in rows
            if r.payload.get("decision_context_version") == service.DECISION_CONTEXT_VERSION
        ]

        def aggregate(records):
            stages = Counter(
                stage
                for r in records
                for stage, outcome in (r.payload.get("evaluation") or {}).get("funnel", [])
                if outcome == "PASS"
            )
            tiers = Counter((r.payload.get("comparables") or {}).get("tier") for r in records)
            watches = [
                r.payload
                for r in records
                if r.payload.get("opportunity", {}).get("decision") in ("WATCH", "STRONG_WATCH")
            ]
            return {
                "sampled_decisions": len(records),
                "fresh": stages["FRESH_CURRENT_LISTING"],
                "liquid_collection": stages["COLLECTION_LIQUIDITY"],
                **{f"comparable_tier_{t}": tiers[t] for t in "ABCDE"},
                "passed_trend": stages["PRICE_TREND"],
                "passed_competition": stages["ACTIVE_COMPETITION"],
                "passed_economics": stages["PRICE_DISCOUNT"],
                "watch": len(watches),
                "watch_with_controls": sum(bool(p.get("controls")) for p in watches),
                "watch_without_controls": sum(not p.get("controls") for p in watches),
                "control_match_rate": str(
                    Decimal(sum(bool(p.get("controls")) for p in watches)) / len(watches)
                )
                if watches
                else None,
                "reasons": dict(
                    Counter(reason for r in records for reason in r.payload.get("reasons", []))
                ),
            }

        old = [
            r
            for r in before
            if "INSUFFICIENT_MODEL_BACKDROP_HISTORY" in r.payload.get("reasons", [])
        ]
        selected = list({r.payload["source_asset_id"]: r for r in reversed(old)}.values())[:12]
        replay = []
        for original in selected:
            p = original.payload
            t = datetime.fromisoformat(p["knowledge_cutoff"])
            try:
                async with sessions.begin() as s:
                    await s.execute(text("SET TRANSACTION READ ONLY"))
                    await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
                    artifact = await s.get(FlipArtifact, UUID(p["calibration_artifact_id"]))
                    if not artifact or max(artifact.observed_at, artifact.ingested_at) > t:
                        raise ValueError("calibration_unavailable")
                    proposal = artifact.payload["collections"][p["source_collection_id"]][
                        "proposal"
                    ]
                    window = int(
                        (
                            datetime.fromisoformat(artifact.payload["observations_cutoff"])
                            - datetime.fromisoformat(artifact.payload["window_start"])
                        ).total_seconds()
                    )
                    policy = DecisionPolicy(
                        artifact.payload["calibration_id"],
                        proposal["minimum_hourly_sales"],
                        proposal["minimum_comparables"],
                        Decimal(proposal["minimum_discount"]),
                        min(cfg.analytics_stale_seconds, proposal["stale_seconds"]),
                        discount_cohort="COLLECTION_LEVEL",
                        comparable_window_seconds=window,
                    )
                    sold, cap = await service.read_rows(s, "history_sold", t, cap=2000)
                    metadata, _ = await service.read_rows(s, "nft_metadata", t, cap=2000)
                    quotes, _ = await service.read_rows(
                        s, "listing_quote", t, days=cfg.analytics_stale_seconds / 86400, cap=2000
                    )
                    quote = await s.get(MarketplaceEvidence, UUID(p["source_evidence_ids"][0]))
                meta = {}
                for row in metadata:
                    meta.setdefault(row.source_asset_id, row)
                for row in quotes:
                    if service.attributes(row, row.source_asset_id, row.source_collection_id, t):
                        previous = meta.get(row.source_asset_id)
                        if previous is None or (
                            previous.source_collection_id == row.source_collection_id
                            and max(previous.observed_at, previous.ingested_at)
                            < max(row.observed_at, row.ingested_at)
                        ):
                            meta[row.source_asset_id] = row
                item, _ = service.candidate(
                    quote, meta.get(quote.source_asset_id), t, cfg.analytics_stale_seconds
                )
                if not item:
                    raise ValueError("candidate_unavailable")
                events = tuple(
                    service.event(r, meta, t)
                    for r in sold
                    if r.event_at and r.source_asset_id and r.source_collection_id
                )
                context = p["context"]
                hour = [
                    e
                    for e in events
                    if e.kind == "history_sold"
                    and e.collection == item.collection
                    and t - timedelta(hours=1) < e.event_at <= t
                ]
                concentration = bool(hour) and all(
                    e.buyer_key and e.seller_key and e.buyer_key != e.seller_key for e in hour
                )
                result = decide(
                    item,
                    events,
                    t,
                    policy,
                    buy_side_verified=True
                    if context["offers"]["count_observed_applicable"]
                    else None,
                    competition_checked=True
                    if context["competition"]["observed_exact_cohort"]
                    else None,
                    fee_fields_verified=context["fees"]["status"] == "VERIFIED",
                    concentration_checked=concentration,
                )
                replay.append(
                    {
                        "original_id": str(original.id),
                        "cutoff": t.isoformat(),
                        "tier": dict(result.context).get("tier"),
                        "decision": result.decision,
                        "reasons": result.reasons,
                        "funnel": result.funnel,
                        "history_capped": cap,
                    }
                )
            except Exception as exc:
                replay.append({"original_id": str(original.id), "error_type": type(exc).__name__})
        counts = Counter(r.get("tier") for r in replay if "error_type" not in r)
        report = {
            "at": at.isoformat(),
            "basis": "BOUNDED_PARTIAL_SAMPLES_NOT_PAIRED_TIME_WINDOWS",
            "decision_cap": 1000,
            "before": aggregate(before),
            "after": aggregate(after),
            "current_cycle": {
                k: state.state.get(k)
                for k in ["cutoff", "signal_funnel", "research_coverage", "watch", "policy_status"]
            }
            if state
            else None,
            "old_exact_rejections_in_sample": len(old),
            "old_exact_rejections_unique_assets_sampled": len(selected),
            "counterfactual": {
                "no_usable_comparables": counts[None],
                "model": counts["C"],
                "backdrop": counts["D"],
                "collection": counts["E"],
                "exact_now": counts["A"],
                "all_gates_passed": sum(
                    r.get("decision") in ("LIQUID_WATCH", "HOT_FLOW") for r in replay
                ),
                "errors": sum("error_type" in r for r in replay),
                "rows": replay,
            },
            "counterfactual_is_live_signal": False,
            "paper_only": True,
        }
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in report.items() if k not in ["counterfactual"]}))
        print(json.dumps({k: v for k, v in report["counterfactual"].items() if k != "rows"}))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    try:
        asyncio.run(run(args.output))
    except Exception as exc:
        print(json.dumps({"status": "READ_UNAVAILABLE", "error_type": type(exc).__name__}))
        raise SystemExit(1) from None
