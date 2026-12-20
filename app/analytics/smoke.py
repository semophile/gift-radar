"""Read-only analytics smoke on already stored real observations; no source calls."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select, text

from app.analytics.api import router
from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.models import (
    CollectionSnapshot,
    GiftAttribute,
    ListingSnapshot,
    Offer,
    PaperOrder,
    Sale,
    Signal,
)


async def run(output: Path) -> dict:
    cfg = Settings(collectors_enabled=False)
    engine, sessions = database(cfg)
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    tables = (ListingSnapshot, CollectionSnapshot, GiftAttribute, Sale, Offer, Signal, PaperOrder)

    async def counts():
        async with sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            return {
                model.__tablename__: await session.scalar(select(func.count()).select_from(model))
                for model in tables
            }

    try:
        before = await counts()
        async with sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            at = await session.scalar(
                select(
                    func.max(
                        func.greatest(ListingSnapshot.observed_at, ListingSnapshot.ingested_at)
                    )
                )
            )
            revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
        if at is None or at > utcnow():
            raise ValueError("no_available_historical_cutoff")
        collections = sorted(
            set(cfg.collection_ids("telegram"))
            | set(cfg.collection_ids("portals"))
            | set(cfg.collection_ids("tonnel"))
        )
        if not collections:
            raise ValueError("no_configured_collection_scopes")
        results = {}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://analytics-smoke"
        ) as client:
            for collection in collections:
                params = {"collection_id": collection, "as_of": at.isoformat()}
                responses = {}
                for route in ("current", "compare", "history", "opportunities", "listings"):
                    response = await client.get(f"/analytics/{route}", params=params)
                    if response.status_code != 200:
                        raise ValueError("analytics_endpoint_unavailable")
                    responses[route] = response.json()
                listings = responses["listings"]["items"]
                if listings:
                    listing_id = listings[0]["listing_id"]
                    response = await client.get(
                        f"/analytics/listings/{listing_id}/comparables", params=params
                    )
                    if response.status_code != 200:
                        raise ValueError("comparables_endpoint_unavailable")
                    responses["comparables_sample"] = response.json()
                now_response = await client.get(
                    "/analytics/current", params={"collection_id": collection}
                )
                if now_response.status_code != 200:
                    raise ValueError("current_endpoint_unavailable")
                responses["current_now"] = now_response.json()
                # Native XTR is separate; no USD, TON conversion or synthesized FX.
                xtr = await client.get("/analytics/current", params={**params, "currency": "XTR"})
                if xtr.status_code != 200:
                    raise ValueError("xtr_endpoint_unavailable")
                responses["current_xtr"] = xtr.json()
                results[collection] = responses
        after = await counts()
        if before != after:
            raise ValueError("concurrent_history_change_repeat_smoke")
        report = {
            "verified_at": utcnow().isoformat(),
            "historical_as_of": at.isoformat(),
            "database_kind": "native_postgresql",
            "migration": revision,
            "marketplace_requests": 0,
            "collectors_started": False,
            "history_counts_before": before,
            "history_counts_after": after,
            "no_mutations": True,
            "collections": results,
        }
        content = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        await asyncio.to_thread(output.write_text, content, encoding="utf-8")
        return {
            "status": "PASS",
            "output": str(output),
            "historical_as_of": at.isoformat(),
            "collections": collections,
            "snapshot_count": before["listing_snapshots"],
            "no_mutations": True,
            "floors": {key: value["current"]["floor"]["value"] for key, value in results.items()},
            "floors_now": {
                key: value["current_now"]["floor"]["value"] for key, value in results.items()
            },
        }
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("docs/evidence/phase3-analytics-smoke.json")
    )
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args.output.resolve()))
    except Exception as exc:
        print(json.dumps({"status": "FAILED", "code": type(exc).__name__}))
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
