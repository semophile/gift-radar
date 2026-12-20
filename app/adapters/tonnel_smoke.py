"""Bounded actual Tonnel collector smoke, with sanitized captures and PostgreSQL proof."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.adapters.live_smoke import save_fixture
from app.adapters.response_import import sanitize_tonnel_response
from app.adapters.tonnel import TonnelAdapter
from app.collector import collect_once
from app.config import Settings
from app.db import database


async def run() -> dict[str, Any]:
    settings = Settings().model_copy(
        update={
            "tonnel_enabled": True,
            "max_retries": 0,
            "max_pages": 2,
            "page_size": 10,
        }
    )
    if not settings.tonnel_collections or not settings.tonnel_auth_data:
        raise ValueError("verified_scope_and_auth_required")
    adapter = TonnelAdapter(settings)
    engine, sessions = database(settings)
    captures: list[dict[str, Any]] = []
    original_request = adapter.http.request

    async def recording_request(method, path, params=None, json=None):
        rows = await original_request(method, path, params=params, json=json)
        clean = sanitize_tonnel_response(rows)
        metadata = adapter.http.last_response
        if metadata is None:
            raise ValueError("missing_http_metadata")
        capture = {
            "source": "tonnel",
            "origin": adapter.origin,
            "endpoint": adapter.endpoint,
            "capture_kind": "direct_read_only_http",
            "transport": "curl-cffi-chrome-v1",
            "observed_at": metadata["received_at"],
            "observed_at_basis": "http_response_received_at",
            "metadata": metadata,
            "complete": False,
            "mapping_verified": False,
            "scope_mapping_evidence": settings.tonnel_collections[0].mapping_evidence,
            "page": json["page"],
            "data": clean,
        }
        capture_path = await asyncio.to_thread(save_fixture, capture, "tonnel")
        captures.append({**capture, "fixture": capture_path})
        return rows

    # Instrument the real read method; neither fixtures nor MockTransport feed the collector.
    adapter.http.request = recording_request  # type: ignore[method-assign]
    try:
        async with engine.connect() as connection:
            before = await connection.scalar(
                text(
                    "SELECT count(*) FROM listings WHERE source='tonnel'",
                )
            )
        status = await collect_once(adapter, sessions, settings)
        if status in {"success", "partial"} and captures:
            scope = settings.tonnel_collections[0]
            # Repeat page 1 independently of ingestion to measure observation interval/IDs.
            await recording_request(
                "POST",
                adapter.endpoint,
                json={
                    "page": 1,
                    "limit": 10,
                    "ref": 0,
                    "price_range": None,
                    "user_auth": settings.tonnel_auth_data.get_secret_value(),
                    "sort": json.dumps({"message_post_time": -1, "gift_id": -1}),
                    "filter": json.dumps(
                        {
                            "price": {"$exists": True},
                            "buyer": {"$exists": False},
                            "asset": "TON",
                            "gift_name": scope.name,
                        }
                    ),
                },
            )
        queries = {
            "listings": "SELECT source,count(*) FROM listings GROUP BY source ORDER BY source",
            "snapshots": (
                "SELECT l.source,count(*) FROM listing_snapshots s "
                "JOIN listings l ON l.id=s.listing_id "
                "GROUP BY l.source ORDER BY l.source"
            ),
            "run": (
                "SELECT source,status,records_seen,records_created,records_updated,error_code,"
                "latency_ms,started_at,ended_at FROM collector_runs WHERE source='tonnel' "
                "ORDER BY started_at DESC LIMIT 1"
            ),
            "quotes": (
                "SELECT s.currency,count(*),min(s.price) min_price,max(s.price) max_price,"
                "min(s.ingested_at-s.observed_at) min_ingest_lag,"
                "max(s.ingested_at-s.observed_at) max_ingest_lag,"
                "count(s.listed_at) known_listing_times,count(s.seller) seller_values "
                "FROM listing_snapshots s JOIN listings l ON l.id=s.listing_id "
                "WHERE l.source='tonnel' GROUP BY s.currency"
            ),
            "coverage": (
                "SELECT complete,quality FROM collection_snapshots WHERE source='tonnel' "
                "ORDER BY observed_at DESC LIMIT 1"
            ),
            "identities": (
                "SELECT l.source_listing_id,g.collection_id,g.number,"
                "g.collection_verified FROM listings l JOIN gifts g ON g.id=l.gift_id "
                "WHERE l.source='tonnel' ORDER BY l.source_listing_id"
            ),
            "sales_offers": (
                "SELECT (SELECT count(*) FROM sales) sales,(SELECT count(*) FROM offers) offers"
            ),
        }
        proof: dict[str, Any] = {}
        async with engine.connect() as connection:
            for name, query in queries.items():
                result = await connection.execute(text(query))
                proof[name] = [dict(row) for row in result.mappings()]
        pages = [capture for capture in captures if capture["page"] == 1]
        page_sets = [{row["gift_id"] for row in capture["data"]} for capture in captures[:2]]
        repeat = None
        if len(pages) >= 2:
            repeat = {
                "interval_seconds": (
                    datetime.fromisoformat(pages[-1]["observed_at"])
                    - datetime.fromisoformat(pages[0]["observed_at"])
                ).total_seconds(),
                "overlap_ids": len(
                    {row["gift_id"] for row in pages[0]["data"]}
                    & {row["gift_id"] for row in pages[-1]["data"]}
                ),
            }
        report = {
            "verified_at": datetime.now(UTC).isoformat(),
            "collector_status": status,
            "transport": "curl-cffi-chrome-v1",
            "tonnel_listings_before": before,
            "last_http_metadata": adapter.http.last_response,
            "captures": [
                {key: value for key, value in capture.items() if key != "data"}
                for capture in captures
            ],
            "page_sizes": [len(capture["data"]) for capture in captures],
            "page_overlap_ids": len(page_sets[0] & page_sets[1]) if len(page_sets) == 2 else None,
            "repeat_page_one": repeat,
            "database": proof,
            "source_listing_time": "unknown_message_post_time_absent",
        }
        relative = (
            "docs/evidence/phase2-tonnel-collector-"
            + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            + ".json"
        )
        serialized = json.dumps(report, ensure_ascii=True, indent=2, default=str) + "\n"
        await asyncio.to_thread((Path(relative)).write_text, serialized, encoding="utf-8")
        return {
            "status": status,
            "evidence": relative,
            "database": proof,
            "page_sizes": report["page_sizes"],
            "repeat": repeat,
        }
    finally:
        await adapter.close()
        await engine.dispose()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        print(json.dumps(asyncio.run(run()), ensure_ascii=True, default=str))
    except Exception:
        print('{"result":"BLOCKED","code":"tonnel_smoke_or_database_verification_failed"}')
        raise SystemExit(2) from None
