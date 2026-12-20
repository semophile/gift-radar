"""Run bounded causal research; optional persistence writes research artifacts only."""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path

from app.config import Settings
from app.db import database
from app.getgems_flow.research import research_snapshot, save_research


async def run(output: Path, persist: bool):
    cfg = Settings()
    engine, sessions = database(cfg)
    try:
        report = await research_snapshot(sessions, cfg)
        if persist:
            await save_research(sessions, report)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        rows = list(report["collections"].values())
        print(
            json.dumps(
                {
                    "output": str(output),
                    "cutoff": report["observations_cutoff"],
                    "collections": len(rows),
                    "proposals": sum(bool(r["proposal"]) for r in rows),
                    "certified_hours": sorted({r["certified_closed_hours"] for r in rows}),
                    "observed_provider_sold": sum(r["observed_provider_sold"] for r in rows),
                    "rejections": dict(Counter(reason for r in rows for reason in r["reasons"])),
                    "source_caps": report["loader"]["caps"],
                    "persisted_research_only": persist,
                }
            )
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "READ_UNAVAILABLE",
                    "error_type": type(exc).__name__,
                    "source_kind": getattr(exc, "kind", None),
                }
            )
        )
        raise SystemExit(1) from None
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--persist", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.output, args.persist))
