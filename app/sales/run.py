"""Explicit database-only shadow research; read API and collectors never train."""

import argparse
import asyncio
import json
import re
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.sales.api import load_data
from app.sales.research import from_sales_data, run_research


def timestamp(value: str) -> datetime:
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise argparse.ArgumentTypeError("timezone_required")
    return at


async def research_once(sessions, settings: Settings, collection_id: str, currency: str, at):
    if not re.fullmatch(r"[1-9][0-9]{0,63}", collection_id):
        raise ValueError("verified_collection_id_required")
    if currency not in ("TON", "XTR") or at.tzinfo is None or at > utcnow():
        raise ValueError("native_currency_and_nonfuture_aware_asof_required")
    async with asyncio.timeout(settings.analytics_timeout_seconds), sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        data = await load_data(session, collection_id, currency, at, settings.analytics_max_rows)
    frozen = await asyncio.to_thread(from_sales_data, data, at)
    return await asyncio.to_thread(run_research, frozen, collection_id, currency, at)


def save_report(path: Path, report) -> None:
    """Immutable derived artifacts: same content is a retry, different content is refused."""
    body = json.dumps(report.model_dump(mode="json"), ensure_ascii=True, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(body)
    except FileExistsError:
        if path.read_text(encoding="utf-8") != body:
            raise ValueError("research_artifact_already_exists_with_different_content") from None


async def run(args) -> int:
    settings = Settings()
    engine, sessions = database(settings)
    try:
        report = await research_once(
            sessions, settings, args.collection_id, args.currency, args.as_of or utcnow()
        )
        save_report(args.output, report)
        print(
            json.dumps(
                {
                    "status": report.status,
                    "as_of": report.as_of.isoformat(),
                    "collection_id": report.collection_id,
                    "currency": report.currency,
                    "artifact": str(args.output.resolve()),
                    "trading_enabled": False,
                    "thresholds_changed": False,
                }
            )
        )
        return 0
    except Exception:
        print(json.dumps({"error_code": "sale_shadow_research_unavailable"}))
        return 1
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection-id", required=True)
    parser.add_argument("--currency", choices=("TON", "XTR"), default="TON")
    parser.add_argument("--as-of", type=timestamp)
    parser.add_argument("--output", type=Path, required=True)
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
