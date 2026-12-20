"""Bounded paper smoke on real stored snapshots; never contacts a source."""

import argparse
import asyncio
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select, text

from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.models import ListingSnapshot
from app.simulation.api import router
from app.simulation.models import Strategy
from app.simulation.run import execute

SOURCE_TABLES = (
    "marketplaces",
    "collections",
    "collection_aliases",
    "gifts",
    "gift_aliases",
    "listings",
    "listing_snapshots",
    "gift_attributes",
    "collection_snapshots",
    "collector_runs",
    "sales",
    "offers",
    "system_events",
)


async def run(output: Path) -> dict:
    cfg = Settings(collectors_enabled=False)
    engine, sessions = database(cfg)

    async def fingerprints():
        result = {}
        async with sessions.begin() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            for table in SOURCE_TABLES:
                count, digest = (
                    await s.execute(
                        text(
                            "SELECT count(*), "
                            "md5(COALESCE(string_agg(body,'|' ORDER BY body),'')) "
                            f"FROM (SELECT row_to_json(t)::text body FROM {table} t) rows"
                        )
                    )
                ).one()
                result[table] = {"count": count, "digest": digest}
        return result

    try:
        before = await fingerprints()
        async with sessions() as s:
            end = await s.scalar(
                select(
                    func.max(
                        func.greatest(ListingSnapshot.observed_at, ListingSnapshot.ingested_at)
                    )
                )
            )
            revision = await s.scalar(text("SELECT version_num FROM alembic_version"))
        if end is None or end > utcnow():
            raise ValueError("no_available_historical_cutoff")
        start = end - timedelta(hours=2)
        collections = sorted(
            set(cfg.collection_ids("telegram"))
            | set(cfg.collection_ids("portals"))
            | set(cfg.collection_ids("tonnel"))
        )
        records = []
        for collection in collections:
            for mode in ("optimistic", "conservative", "observed-only"):
                stored = await execute(collection, "TON", start, end, Strategy(fill_mode=mode), cfg)
                result = stored.result
                records.append(
                    {
                        "run_id": result.id,
                        "collection_id": collection,
                        "fill_mode": mode,
                        "recorded_at": stored.recorded_at.isoformat(),
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "dataset_digest": result.dataset_digest,
                        "signals_by_kind": dict(Counter(s.kind for s in result.signals)),
                        "orders_by_state": dict(Counter(o.state for o in result.orders)),
                        "metrics": {
                            k: v.model_dump(mode="json") for k, v in result.metrics.items()
                        },
                        "limitations": result.limitations,
                    }
                )
        app = FastAPI()
        app.include_router(router(sessions, cfg))
        checks = {}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://paper-smoke"
        ) as c:
            for record in records:
                statuses = {}
                for path in ("/signals", "/paper/positions", "/paper/trades", "/backtest/results"):
                    response = await c.get(path, params={"run_id": record["run_id"]})
                    if response.status_code != 200:
                        raise ValueError("simulation_api_smoke_failed")
                    statuses[path] = {
                        "status": 200,
                        "items_available": response.json()["items_available"],
                    }
                checks[record["run_id"]] = statuses
            for collection in collections:
                responses = {}
                for label, at in (("historical", end), ("current", utcnow())):
                    response = await c.get(
                        "/signals/current",
                        params={"collection_id": collection, "as_of": at.isoformat()},
                    )
                    if response.status_code != 200:
                        raise ValueError("current_signals_api_smoke_failed")
                    responses[label] = {
                        "as_of": at.isoformat(),
                        "status": 200,
                        "signals_by_kind": dict(
                            Counter(x["kind"] for x in response.json()["items"])
                        ),
                        "candidates_truncated": response.json()["candidates_truncated"],
                    }
                checks[collection] = responses
        after = await fingerprints()
        if after != before:
            raise ValueError("source_history_changed_during_simulation")
        evidence = {
            "checked_at": utcnow().isoformat(),
            "revision": revision,
            "source_calls": 0,
            "marketplace_mutations": 0,
            "wallet_operations": 0,
            "simulation_only": True,
            "source_history_unchanged": True,
            "source_tables_before": before,
            "source_tables_after": after,
            "runs": records,
            "api_checks": checks,
        }
        await asyncio.to_thread(output.write_text, json.dumps(evidence, indent=2), encoding="utf-8")
        return evidence
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Stored real data paper smoke, no source requests")
    parser.add_argument(
        "--output", type=Path, default=Path("docs/evidence/phase4-paper-backtest-smoke.json")
    )
    args = parser.parse_args()
    try:
        evidence = asyncio.run(run(args.output))
        for result in evidence["runs"]:
            print(
                f"{result['collection_id']} {result['fill_mode']}: "
                f"entries={result['metrics']['simulated_entries']['value']} "
                f"exits={result['metrics']['simulated_exits']['value']}"
            )
        print("source_history_unchanged=true source_calls=0 marketplace_mutations=0")
    except Exception as exc:
        print(f"paper_smoke_failed={type(exc).__name__}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
