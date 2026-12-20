"""GET-only read models. Reading a forecast never starts training or writes records."""

import asyncio
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import func, select, text

from app.domain import utcnow
from app.learning.integrity import drift_diagnostics, readiness
from app.learning.models import LIMITATIONS, ModelReport
from app.models import LearningArtifact
from app.repository import learning_artifacts, learning_feedback_metrics


def router(sessions) -> APIRouter:
    routes = APIRouter(prefix="/learning", tags=["read-only learning"])

    async def read(
        kind,
        at,
        collection_id=None,
        currency=None,
        horizon=None,
        limit=100,
        key=None,
        worker_state=None,
    ):
        cutoff = at or utcnow()
        if cutoff > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        try:
            async with asyncio.timeout(10), sessions.begin() as session:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                result = await learning_artifacts(
                    session,
                    kind,
                    cutoff,
                    collection_id,
                    currency,
                    horizon,
                    limit,
                    key,
                    worker_state,
                    metadata_only=True,
                )
            # Model internals aren't needed by API callers; retain model hash/version/evidence.
            return [
                {
                    "recorded_at": r["recorded_at"],
                    "result": {k: v for k, v in r["result"].items() if k != "model_json"},
                }
                for r in result
            ]
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "learning_storage_unavailable") from None

    @routes.get("/status")
    async def status(as_of: AwareDatetime | None = None):
        rows = await read("worker", as_of, limit=1)
        if not rows:
            return {
                "state": "not_started",
                "learning": "INSUFFICIENT_HISTORY",
                "trading_enabled": False,
                "limitations": LIMITATIONS,
            }
        row = rows[0]
        age = ((as_of or utcnow()) - row["recorded_at"]).total_seconds()
        completed = await read("worker", as_of, limit=1, worker_state="waiting")
        last_completed = None
        if completed:
            scopes = completed[0]["result"].get("scopes", [])
            last_completed = {
                "recorded_at": completed[0]["recorded_at"],
                "trained": sum(
                    s.get("status") in {"EXPERIMENTAL", "SHADOW_VALIDATED"} for s in scopes
                ),
                "validated": sum(s.get("status") == "SHADOW_VALIDATED" for s in scopes),
                "basis": "last_completed_cycle_not_current_training_progress",
            }
        return {
            **row["result"],
            "recorded_at": row["recorded_at"],
            "heartbeat_age_seconds": age,
            "worker_alive": age < 180 or (row["result"].get("state") == "training" and age < 900),
            "last_completed": last_completed,
            "heartbeat_basis": "last_worker_event_not_proof_of_complete_market",
            "limitations": LIMITATIONS,
        }

    def register(path: str, kind: str):
        async def endpoint(
            as_of: AwareDatetime | None = None,
            collection_id: str | None = Query(default=None, pattern=r"^[1-9][0-9]*$"),
            currency: str | None = Query(default=None, pattern=r"^(TON|XTR)$"),
            horizon_seconds: int | None = Query(default=None, ge=60, le=604800),
            limit: int = Query(default=50, ge=1, le=100),
        ):
            rows = await read(kind, as_of, collection_id, currency, horizon_seconds, limit)
            return {
                "as_of": as_of or utcnow(),
                "items": rows,
                "limit": limit,
                "may_have_more": len(rows) == limit,
                "limitations": LIMITATIONS,
            }

        routes.add_api_route(path, endpoint, methods=["GET"], name="learning_" + kind)

    register("/models", "model")
    register("/forecasts", "forecast")
    register("/evaluations", "evaluation")

    @routes.get("/readiness")
    async def learning_readiness(
        as_of: AwareDatetime | None = None, limit: int = Query(default=12, ge=1, le=50)
    ):
        at = as_of or utcnow()
        # Bounded most-recent scope models; explicit sample, not a census ranking.
        rows = await read("model", at, limit=100)
        unique = {}
        for row in rows:
            value = ModelReport.model_validate(row["result"])
            key = (value.collection_id, value.currency, value.horizon_seconds)
            if key not in unique:
                unique[key] = value
        items = [readiness(value) for value in unique.values()]
        items.sort(
            key=lambda item: (-item["independent_ticks"], len(item["blockers"]), item["model_id"])
        )
        return {
            "as_of": at,
            "items": items[:limit],
            "candidate_models_examined": len(rows),
            "bounded_recent_sample": True,
            "champion": "persistence_baseline",
            "no_exact_validation_date": True,
            "tonapi_labels_eligible": False,
            "probability_target": "INSUFFICIENT_EXECUTION_LABELS",
            "survival_target": "existing_right_censored_research_only",
            "paper_evaluation": "existing_immutable_ask_proxy_simulation_unknown_costs",
            "real_trading": False,
        }

    @routes.get("/drift")
    async def learning_drift(model_id: UUID, as_of: AwareDatetime | None = None):
        rows = await read("model", as_of, key=model_id, limit=1)
        if not rows:
            raise HTTPException(404, "model_not_available_at_asof")
        report = ModelReport.model_validate(rows[0]["result"])
        outcomes = await read(
            "evaluation",
            as_of,
            report.collection_id,
            report.currency,
            report.horizon_seconds,
            limit=100,
        )
        eligible = [r["result"] for r in outcomes if r["result"].get("model_id") == str(model_id)]
        return {
            "model_id": model_id,
            **drift_diagnostics(eligible, report.policy),
            "bounded_recent_sample": True,
        }

    @routes.get("/metrics")
    async def metrics(as_of: AwareDatetime | None = None):
        at = as_of or utcnow()
        if at > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        try:
            async with asyncio.timeout(10), sessions.begin() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                rows = await learning_feedback_metrics(session, at)
        except Exception:
            raise HTTPException(503, "learning_metrics_unavailable") from None
        return {
            "as_of": at,
            "items": rows,
            "aggregation": "macro_mean_per_utc_hour_within_collection_currency_horizon_model",
            "basis": "future_observed_cohort_ask_proxy",
            "realized_profit": None,
            "sales_prediction_quality": None,
            "limitations": LIMITATIONS,
        }

    @routes.get("/models/{model_id}")
    async def model(model_id: UUID, as_of: AwareDatetime | None = None):
        rows = await read("model", as_of, key=model_id, limit=1)
        if not rows:
            raise HTTPException(404, "model_not_available_at_asof")
        return rows[0]

    @routes.get("/dashboard")
    async def dashboard(as_of: AwareDatetime | None = None):
        at: datetime = as_of or utcnow()
        if at > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        worker = await status(at)
        models = await read("model", at, limit=24)
        async with sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            counts = (
                await session.execute(
                    select(LearningArtifact.kind, func.count())
                    .where(LearningArtifact.as_of <= at, LearningArtifact.recorded_at <= at)
                    .group_by(LearningArtifact.kind)
                )
            ).all()
        return {
            "as_of": at,
            "worker": worker,
            "artifact_counts": dict(counts),
            "models": models,
            "models_may_have_more": len(models) == 24,
            "feedback": await metrics(at),
            "limitations": LIMITATIONS,
        }

    return routes
