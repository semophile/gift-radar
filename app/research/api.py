import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import text

from app.domain import Canonical, utcnow
from app.repository import collector_status, dataset_growth, discovery_status, research_reports


class Options(Canonical):
    as_of: AwareDatetime
    collection_id: str | None


def router(sessions, settings, status_sessions=None) -> APIRouter:
    status_sessions = status_sessions or sessions
    routes = APIRouter(prefix="/research", tags=["read-only research"])
    # Exact full-history counts are expensive. Live monitor requests reuse a
    # bounded read model with its REAL cutoff; explicit as-of reads stay exact.
    growth_cache = {}
    cache_path = Path(__file__).resolve().parents[2] / ".local-runtime/dataset-growth-cache.json"
    try:
        saved = json.loads(cache_path.read_text(encoding="utf-8-sig"))
        for key in ("1", "24"):
            value = saved.get(key)
            if not isinstance(value, dict):
                continue
            cutoff = datetime.fromisoformat(value["as_of"])
            if cutoff.tzinfo is None or cutoff > utcnow():
                continue
            if value["total_snapshots"] != sum(int(x["snapshots"]) for x in value["sources"]):
                continue
            value["as_of"] = cutoff
            growth_cache[int(key)] = value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    growth_jobs: dict[int, asyncio.Task] = {}
    growth_attempts = {}
    growth_errors: dict[int, str] = {}

    async def refresh_growth(hours):
        at = utcnow()
        growth_attempts[hours] = at
        try:
            async with asyncio.timeout(300), status_sessions.begin() as s:
                await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                # Background-only budget, never the interactive request path.
                await s.execute(text("SET LOCAL statement_timeout='240000ms'"))
                await s.execute(text("SET LOCAL work_mem='64MB'"))
                growth_cache[hours] = await dataset_growth(s, at, at - timedelta(hours=hours))
                growth_errors.pop(hours, None)
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = cache_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(growth_cache, default=str), encoding="utf-8")
                temporary.replace(cache_path)
            except OSError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            growth_errors[hours] = type(exc).__name__
        finally:
            growth_jobs.pop(hours, None)

    def options(
        as_of: AwareDatetime | None = None,
        collection_id: Annotated[str | None, Query(pattern=r"^[1-9][0-9]*$", max_length=64)] = None,
    ):
        at = as_of or utcnow()
        if at > utcnow():
            raise HTTPException(422, detail="future_as_of_not_supported")
        return Options(as_of=at, collection_id=collection_id)

    async def read(opts, fn):
        try:
            async with asyncio.timeout(settings.analytics_timeout_seconds), sessions.begin() as s:
                await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                return await fn(s)
        except LookupError:
            raise HTTPException(404, detail="research_not_available_at_cutoff") from None
        except Exception:
            raise HTTPException(503, detail="research_storage_unavailable") from None

    async def get_report(s, opts, report_id):
        rows = await research_reports(s, opts.as_of, report_id, opts.collection_id, 1)
        if not rows:
            raise LookupError("report_missing")
        return rows[0]

    @routes.get("/collector-status")
    async def collectors(opts: Annotated[Options, Depends(options)]):
        return await read(opts, lambda s: collector_status(s, settings, opts.as_of))

    @routes.get("/dataset-growth")
    async def growth(
        opts: Annotated[Options, Depends(options)],
        hours: Annotated[int, Query(ge=1, le=744)] = 24,
        as_of: AwareDatetime | None = None,
    ):
        if as_of is None and opts.collection_id is None and hours in (1, 24):
            cached = growth_cache.get(hours)
            age = (utcnow() - cached["as_of"]).total_seconds() if cached else None
            attempted = growth_attempts.get(hours)
            if (
                (age is None or age >= 900)
                and not growth_jobs
                and (attempted is None or (utcnow() - attempted).total_seconds() >= 900)
            ):
                growth_jobs[hours] = asyncio.create_task(refresh_growth(hours))
            if cached is None:
                raise HTTPException(
                    503,
                    detail="dataset_growth_read_model_unavailable"
                    if hours in growth_errors
                    else "dataset_growth_read_model_warming",
                )
            return {
                **cached,
                "read_model_age_seconds": age,
                "read_model_stale": age is None or age >= 1800,
                "refresh_in_progress": hours in growth_jobs,
                "refresh_error": growth_errors.get(hours),
            }
        return await read(
            opts,
            lambda s: dataset_growth(
                s, opts.as_of, opts.as_of - timedelta(hours=hours), opts.collection_id
            ),
        )

    @routes.get("/discovery-status")
    async def discovery(opts: Annotated[Options, Depends(options)]):
        return await read(opts, lambda s: discovery_status(s, settings, opts.as_of))

    @routes.get("/reports")
    async def reports(
        opts: Annotated[Options, Depends(options)], limit: Annotated[int, Query(ge=1, le=20)] = 10
    ):
        async def calculate(s):
            rows = await research_reports(
                s, opts.as_of, collection_id=opts.collection_id, limit=limit + 1
            )
            return {
                "as_of": opts.as_of,
                "truncated": len(rows) > limit,
                "items": [
                    {
                        "id": row["result"].id,
                        "recorded_at": row["recorded_at"],
                        "collection_id": row["result"].collection_id,
                        "start": row["result"].start,
                        "split": row["result"].split,
                        "end": row["result"].end,
                        "status": row["result"].status,
                    }
                    for row in rows[:limit]
                ],
            }

        return await read(opts, calculate)

    @routes.get("/reports/{report_id}")
    async def report(report_id: UUID, opts: Annotated[Options, Depends(options)]):
        return await read(opts, lambda s: get_report(s, opts, report_id))

    @routes.get("/reports/{report_id}/{section}")
    async def section(report_id: UUID, section: str, opts: Annotated[Options, Depends(options)]):
        if section not in {
            "rejection-funnel",
            "threshold-sweep",
            "walk-forward",
            "paper-performance",
            "signal-counts",
            "sufficiency",
        }:
            raise HTTPException(404, detail="research_section_unknown")

        async def calculate(s):
            r = (await get_report(s, opts, report_id))["result"]
            baseline = r.calibration_trials[0]
            selected = next(
                t
                for t in r.calibration_trials
                if t.variant.name == r.walk_forward.evaluated_variant
            )
            outputs = {
                "rejection-funnel": {
                    "full_history_baseline_diagnostic_only": r.full_history_baseline.diagnostics,
                    "calibration": baseline.diagnostics,
                    "validation": r.walk_forward.validation.diagnostics,
                },
                "threshold-sweep": r.calibration_trials,
                "walk-forward": r.walk_forward,
                "signal-counts": {
                    "evaluated_variant": selected.variant.name,
                    "calibration": selected.diagnostics.signal_counts,
                    "validation": r.walk_forward.validation.diagnostics.signal_counts,
                },
                "paper-performance": {
                    "evaluated_variant": selected.variant.name,
                    "calibration": selected.paper_metrics,
                    "validation": r.walk_forward.validation.paper_metrics,
                },
                "sufficiency": {
                    "status": r.status,
                    "recommended_additional_days": r.additional_collection_days,
                    "calibration": r.walk_forward.calibration_sufficiency,
                    "validation": r.walk_forward.validation_sufficiency,
                },
            }
            return {
                "report_id": r.id,
                "as_of": opts.as_of,
                "section": section,
                "result": outputs[section],
            }

        return await read(opts, calculate)

    @routes.get("/dashboard")
    async def dashboard(opts: Annotated[Options, Depends(options)]):
        async def calculate(s):
            rows = await research_reports(s, opts.as_of, collection_id=opts.collection_id, limit=11)
            return {
                "as_of": opts.as_of,
                "collectors": await collector_status(s, settings, opts.as_of),
                "discovery": await discovery_status(s, settings, opts.as_of),
                "growth": await dataset_growth(
                    s, opts.as_of, opts.as_of - timedelta(days=1), opts.collection_id
                ),
                "research": [
                    {
                        "id": row["result"].id,
                        "status": row["result"].status,
                        "additional_collection_days": row["result"].additional_collection_days,
                        "collection_id": row["result"].collection_id,
                    }
                    for row in rows[:10]
                ],
                "research_truncated": len(rows) > 10,
                "mode": "paper",
                "marketplace_write_enabled": False,
            }

        return await read(opts, calculate)

    return routes
