"""Explicit local simulation command. Writes only paper records, never calls adapters."""

import argparse
import asyncio
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select, text

from app.analytics.models import Currency, Policy
from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.models import CollectionRow
from app.repository import analytics_data, persist_simulation
from app.simulation.backtest import run_backtest
from app.simulation.models import StoredResult, Strategy


async def execute(
    collection_id: str,
    currency: Currency,
    start: datetime,
    end: datetime,
    strategy: Strategy,
    settings: Settings | None = None,
) -> StoredResult:
    if not collection_id.isdigit() or start.tzinfo is None or end.tzinfo is None:
        raise ValueError("numeric_collection_and_aware_range_required")
    if start > end or end > utcnow():
        raise ValueError("historical_range_required")
    settings = settings or Settings()
    engine, sessions = database(settings)
    try:
        async with sessions.begin() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if (
                await s.scalar(select(CollectionRow.id).where(CollectionRow.id == collection_id))
                is None
            ):
                raise ValueError("collection_not_found")
            data = await analytics_data(
                s, collection_id, currency, end, start, settings.analytics_max_rows
            )
        result = await asyncio.to_thread(
            run_backtest, data, collection_id, currency, start, end, strategy
        )
        async with sessions.begin() as s:
            return await persist_simulation(
                s, result, max_bytes=settings.simulation_max_artifact_bytes
            )
    finally:
        await engine.dispose()


def aware(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise argparse.ArgumentTypeError("ISO timestamp must include timezone")
    return result


def main():
    parser = argparse.ArgumentParser(description="Paper backtest from stored observations only")
    parser.add_argument("--collection-id", required=True)
    parser.add_argument("--start", type=aware, required=True)
    parser.add_argument("--end", type=aware, default=None)
    parser.add_argument("--currency", choices=("TON", "XTR"), default="TON")
    parser.add_argument(
        "--mode",
        choices=("optimistic", "conservative", "observed-only", "confirmed-evidence-only"),
        default="observed-only",
    )
    parser.add_argument("--step-seconds", type=int, default=300)
    parser.add_argument("--minimum-score", type=Decimal, default=Decimal(5))
    parser.add_argument("--hypothetical-fee-bps", type=Decimal, default=None)
    parser.add_argument("--hypothetical-flat-fee", type=Decimal, default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    try:
        settings = Settings()
        strategy = Strategy(
            analytics=Policy(
                stale_after_seconds=settings.analytics_stale_seconds,
                max_source_skew_seconds=settings.analytics_max_skew_seconds,
                minimum_comparables=settings.analytics_min_comparables,
            ),
            fill_mode=args.mode,
            step_seconds=args.step_seconds,
            minimum_opportunity_score=args.minimum_score,
            hypothetical_fee_bps=args.hypothetical_fee_bps,
            hypothetical_flat_fee=args.hypothetical_flat_fee,
        )
        stored = asyncio.run(
            execute(
                args.collection_id,
                args.currency,
                args.start,
                args.end or utcnow(),
                strategy,
                settings,
            )
        )
        if args.output:
            args.output.write_text(stored.model_dump_json(indent=2), encoding="utf-8")
        print(f"simulation_only=true run_id={stored.result.id}")
        for name in ("simulated_entries", "simulated_exits", "gross_pnl"):
            print(f"{name}={stored.result.metrics[name].value}")
    except Exception as exc:
        print(f"simulation_failed={type(exc).__name__}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
