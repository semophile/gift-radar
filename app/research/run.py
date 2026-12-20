import argparse
import asyncio
from datetime import datetime
from pathlib import Path

from sqlalchemy import select, text

from app.analytics.models import Currency, Policy
from app.config import Settings
from app.db import database
from app.domain import utcnow
from app.models import CollectionRow
from app.repository import analytics_data, persist_research
from app.research.engine import run_research
from app.research.models import ResearchPolicy, ResearchResult
from app.simulation.models import Strategy
from app.simulation.run import aware


async def execute(
    collection_id: str,
    currency: Currency,
    start: datetime,
    split: datetime,
    end: datetime,
    policy: ResearchPolicy | None = None,
    settings: Settings | None = None,
) -> ResearchResult:
    cfg = settings or Settings()
    if not start < split < end or end > utcnow():
        raise ValueError("historical_chronological_split_required")
    engine, sessions = database(cfg)
    try:
        async with sessions.begin() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if (
                await s.scalar(select(CollectionRow.id).where(CollectionRow.id == collection_id))
                is None
            ):
                raise ValueError("collection_missing")
            data = await analytics_data(
                s, collection_id, currency, end, start, cfg.research_max_rows
            )
        baseline = Strategy(
            analytics=Policy(
                stale_after_seconds=cfg.analytics_stale_seconds,
                max_source_skew_seconds=cfg.analytics_max_skew_seconds,
                minimum_comparables=cfg.analytics_min_comparables,
            )
        )
        report = await asyncio.to_thread(
            run_research, data, collection_id, currency, start, split, end, baseline, policy
        )
        async with sessions.begin() as s:
            await persist_research(s, report, max_bytes=cfg.research_max_artifact_bytes)
        return report
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Historical ask research, no live policy mutation")
    parser.add_argument("--collection-id", required=True)
    parser.add_argument("--currency", choices=("TON", "XTR"), default="TON")
    parser.add_argument("--start", required=True, type=aware)
    parser.add_argument("--split", required=True, type=aware)
    parser.add_argument("--end", required=True, type=aware)
    parser.add_argument("--step-seconds", type=int, default=300)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = asyncio.run(
            execute(
                args.collection_id,
                args.currency,
                args.start,
                args.split,
                args.end,
                ResearchPolicy(step_seconds=args.step_seconds),
            )
        )
        if args.output:
            args.output.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        print(f"research={result.status} report_id={result.id}")
        print(f"recommended_additional_days={result.additional_collection_days}")
    except Exception as exc:
        print(f"research_failed={type(exc).__name__}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
