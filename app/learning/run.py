"""Explicit bounded DB-only learning cycle; never starts collectors."""

import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy import text

from app.config import Settings
from app.db import database
from app.learning.worker import WORKER_LOCK, cycle


async def execute() -> dict:
    cfg = Settings()
    engine, sessions = database(cfg)
    try:
        async with engine.connect() as connection:
            acquired = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK}
            )
            if not acquired:
                return {"status": "already_running", "collectors_started": False}
            try:
                return await cycle(sessions, cfg)
            finally:
                await connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK}
                )
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(
        description="Read-only market learning; derived DB writes only"
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = asyncio.run(execute())
        if args.output:
            args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(
            json.dumps(
                {
                    "learning_cycle": result.get("status", "complete"),
                    "counters": result.get("counters", {}),
                    "collectors_started": False,
                }
            )
        )
    except Exception as exc:
        print("learning_failed=" + type(exc).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
