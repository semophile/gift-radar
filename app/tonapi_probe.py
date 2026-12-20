"""Bounded read-only smoke. No configured key means zero external requests."""

import asyncio
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from app.adapters.tonapi import HASH, TonapiClient, address
from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.models import MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import save_market_checkpoint
from app.tonapi import LOCK


async def probe():
    cfg = Settings()
    report: dict[str, Any] = {
        "as_of": utcnow().isoformat(),
        "status": "SKIP",
        "reason": "TONAPI_NOT_CONFIGURED",
        "mode": "shadow",
        "network": cfg.tonapi_network,
        "requests_made": 0,
        "samples": [],
        "verified_executions": 0,
        "verified_prices": 0,
        "labels_created": 0,
    }
    client = TonapiClient(cfg)
    engine, sessions = database(cfg)
    try:
        if not cfg.tonapi_api_key or not cfg.tonapi_api_key.get_secret_value():
            return report
        async with engine.connect() as lock:
            lock = await lock.execution_options(isolation_level="AUTOCOMMIT")
            if not await lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK}):
                report["reason"] = "TONAPI_WORKER_ALREADY_RUNNING_USE_SAVED_EVIDENCE"
                return report
            try:

                async def reserve():
                    now = utcnow()
                    async with sessions.begin() as session:
                        rate = await session.get(MarketplaceCheckpoint, ("tonapi", "rate"))
                        stamps = [
                            t
                            for t in (rate.state.get("reservations", []) if rate else [])
                            if t > now.timestamp() - 3600
                        ]
                        if len(stamps) >= cfg.tonapi_hourly_request_budget:
                            return False
                        stamps.append(now.timestamp())
                        await save_market_checkpoint(
                            session,
                            "tonapi",
                            "rate",
                            {"reservations": stamps, "cooldown_until": client.cooldown_until},
                            now,
                        )
                        return True

                client.reserve = reserve
                async with sessions.begin() as session:
                    await session.execute(text("SET TRANSACTION READ ONLY"))
                    await session.execute(text("SET LOCAL statement_timeout='5000'"))
                    candidates = (
                        await session.scalars(
                            select(MarketplaceEvidence)
                            .where(
                                MarketplaceEvidence.source == "getgems",
                                MarketplaceEvidence.kind == "history_sold",
                            )
                            .order_by(MarketplaceEvidence.event_at.desc())
                            .limit(20)
                        )
                    ).all()
                for row in candidates:
                    asset = address(row.source_asset_id)
                    tx = row.payload.get("data", {}).get("hash")
                    if not asset or not isinstance(tx, str) or not HASH.fullmatch(tx):
                        continue
                    sample: dict[str, Any] = {
                        "provider_candidate_id": str(row.id),
                        "canonical_at_observation": bool(row.gift_id),
                        "reads": [],
                    }
                    for path in ("/v2/nfts/" + asset, "/v2/traces/" + tx, "/v2/events/" + tx):
                        value = await client.read(path)
                        sample["reads"].append(
                            {
                                "endpoint_family": path.split("/")[2],
                                "status": value["status"],
                                "digest": value.get("digest"),
                            }
                        )
                        if value["status"] != "OK":
                            break
                    report["samples"].append(sample)
                    if len(report["samples"]) >= 3:
                        break
                report.update(
                    status="PASS"
                    if report["samples"]
                    and all(r["status"] == "OK" for s in report["samples"] for r in s["reads"])
                    else "BLOCKED",
                    reason="bounded_read_smoke_not_execution_verification",
                    metrics=dict(client.metrics),
                )
            finally:
                await lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK})
    except Exception as exc:
        report.update(status="BLOCKED", reason=type(exc).__name__)
    finally:
        report["requests_made"] = client.metrics["requests_total"]
        await client.close()
        await engine.dispose()
    return report


def main():
    report = asyncio.run(probe())
    dest = Path("docs/evidence/tonapi-live-smoke-test.json")
    if dest.exists():
        dest = dest.with_stem(dest.stem + "-" + utcnow().strftime("%Y%m%dT%H%M%SZ"))
    dest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "status": report["status"],
                "reason": report["reason"],
                "requests_made": report["requests_made"],
                "artifact": str(dest),
            }
        )
    )


if __name__ == "__main__":
    main()
