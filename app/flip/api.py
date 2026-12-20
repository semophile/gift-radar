"""GET-only Flip Intelligence; reads perform no source IO, training or writes."""

import asyncio
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from pydantic import AwareDatetime
from sqlalchemy import select, text

from app.domain import utcnow
from app.flip.engine import evaluate
from app.flip.features import visual_neighbors
from app.flip.models import FlipPolicy
from app.flip.repository import artifacts, context
from app.flip.storage import FlipArtifact
from app.flip.visual import visual_facts


def router(sessions):
    routes = APIRouter(prefix="/flip", tags=["paper-only flip intelligence"])

    def cutoff(value):
        at = value or utcnow()
        if at > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        return at

    async def read(kind, at, limit=100):
        at = cutoff(at)
        try:
            async with asyncio.timeout(10), sessions.begin() as s:
                await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
                rows = await artifacts(s, kind, at, limit)
                return {"as_of": at, "items": [r.payload for r in rows], "mode": "paper"}
        except Exception:
            raise HTTPException(503, "flip_read_unavailable") from None

    @routes.get("/status")
    async def status(as_of: AwareDatetime | None = None):
        result = await read("cycle", as_of, 1)
        current = result["items"][0] if result["items"] else None
        state = "NOT_STARTED"
        if current:
            from datetime import datetime

            age = (result["as_of"] - datetime.fromisoformat(current["at"])).total_seconds()
            state = (
                "STALE"
                if age > current.get("interval_seconds", 300) * 2
                else "PAPER_RESEARCH_RUNNING"
            )
        return {
            "status": state,
            "cycle": current,
            "as_of": result["as_of"],
            "trading_enabled": False,
        }

    @routes.get("/decisions")
    async def decisions(as_of: AwareDatetime | None = None, limit: int = Query(50, ge=1, le=200)):
        return await read("decision", as_of, limit)

    @routes.get("/decisions/{key}")
    async def decision(key: UUID, as_of: AwareDatetime | None = None):
        at = cutoff(as_of)
        async with sessions.begin() as s:
            row = await s.get(FlipArtifact, key)
            if not row or row.kind != "decision" or max(row.observed_at, row.ingested_at) > at:
                raise HTTPException(404, "decision_unknown_at_cutoff")
            outcomes = (
                await s.scalars(
                    select(FlipArtifact).where(
                        FlipArtifact.parent_id == key,
                        FlipArtifact.kind == "outcome",
                        FlipArtifact.observed_at <= at,
                        FlipArtifact.ingested_at <= at,
                    )
                )
            ).all()
            return {"decision": row.payload, "outcomes": [o.payload for o in outcomes], "as_of": at}

    @routes.get("/evaluate/{listing_id}")
    async def assessment(listing_id: UUID, as_of: AwareDatetime | None = None):
        at = cutoff(as_of)
        try:
            async with asyncio.timeout(10), sessions.begin() as s:
                await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
                data, facts, coverage = await context(s, listing_id, at, FlipPolicy())
                target_id = next(
                    (UUID(q.gift_id) for q in data.quotes if q.listing_id == str(listing_id)), None
                )
                ids = sorted({UUID(q.gift_id) for q in data.quotes}, key=str)
                subset = list(dict.fromkeys(([target_id] if target_id else []) + ids))[:500]
                visuals = await visual_facts(s, subset, at)
                result = evaluate(data, str(listing_id), at, facts=facts, visuals=visuals)
                return jsonable_encoder(
                    {
                        **result,
                        "evidence_coverage": coverage,
                        "visual_search_coverage": {"candidate_cap": 500, "partial": len(ids) > 500},
                    },
                    custom_encoder={Decimal: str},
                )
        except LookupError:
            raise HTTPException(404, "listing_unknown_at_cutoff") from None
        except Exception:
            raise HTTPException(503, "flip_assessment_unavailable") from None

    @routes.get("/visual/{gift_id}")
    async def visual(gift_id: UUID, as_of: AwareDatetime | None = None):
        at = cutoff(as_of)
        async with sessions() as s:
            facts = await visual_facts(s, [gift_id], at)
            return {
                "canonical_gift_id": gift_id,
                "as_of": at,
                "IMAGE_RESOLUTION": "RESOLVED" if facts else "NOT_RESOLVED_AT_CUTOFF",
                "VISUAL_FEATURE_EXTRACTION": "AVAILABLE" if facts else "PENDING",
                "MARKET_LEARNED_AESTHETIC_PREMIUM": "INSUFFICIENT_HISTORY",
                "descriptor": facts[0].model_dump(mode="json") if facts else None,
            }

    @routes.get("/visual/{gift_id}/neighbors")
    async def neighbors(gift_id: UUID, as_of: AwareDatetime | None = None):
        at = cutoff(as_of)
        async with sessions() as s:
            rows = await artifacts(s, "visual_descriptor", at, 200)
            ids = sorted({r.gift_id for r in rows if r.gift_id} | {gift_id}, key=str)
            facts = await visual_facts(s, ids, at)
            target = next((f for f in facts if f.gift_id == str(gift_id)), None)
            return {
                "as_of": at,
                "canonical_gift_id": gift_id,
                "items": visual_neighbors(target, facts, at) if target else [],
                "basis": "deterministic_color_similarity_not_learned_beauty",
                "partial_search": True,
                "candidate_cap": 200,
            }

    return routes
