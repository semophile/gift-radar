"""Read-only Getgems evidence worker and bounded, sanitized local read models.

Provider SOLD reports are preserved independently of verified executions. No
historical backfill becomes a past training feature: both knowledge clocks apply.
"""

import asyncio
import hashlib
import json
import math
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select, text

from app.adapters.getgems import GetgemsAdapter, page, safe_item
from app.adapters.tonapi import address as native_address
from app.config import Settings
from app.domain import utcnow
from app.models import (
    CollectionAlias,
    CollectionRow,
    Gift,
    GiftAlias,
    MarketplaceCheckpoint,
    MarketplaceEvidence,
    SystemEvent,
)
from app.repository import persist_market_evidence, save_market_checkpoint, verified_settings
from app.status_cache import StatusCache, StatusReadUnavailable

LOCK = 719304205
EVENTS = frozenset(
    (
        "mint",
        "transfer",
        "sold",
        "cancelSale",
        "putUpForSale",
        "putUpForAuction",
        "cancelAuction",
        "burn",
        "luckyBuy",
        "bundleSale",
    )
)
NAME = re.compile(r"^(.{1,256}) #([1-9][0-9]{0,9})$")


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


META_KEYS = frozenset(
    (
        "itemsCount",
        "floorPrice",
        "floorPriceNano",
        "totalVolumeSold",
        "totalVolumeSoldNano",
        "holders",
        "to1",
        "from2to5",
        "from6to24",
        "from25to50",
        "from50",
        "updatedAt",
        "averageNumberOfNftPerOwner",
        "uniqueHolders",
        "attributes",
        "traitType",
        "values",
        "value",
        "count",
        "minPrice",
        "minPriceNano",
    )
)


INTEGER_META = frozenset(
    ("itemsCount", "holders", "to1", "from2to5", "from6to24", "from25to50", "from50", "count")
)
DECIMAL_META = frozenset(
    (
        "floorPrice",
        "floorPriceNano",
        "totalVolumeSold",
        "totalVolumeSoldNano",
        "averageNumberOfNftPerOwner",
        "uniqueHolders",
        "minPrice",
        "minPriceNano",
    )
)


def safe_metadata(value, key=None):
    if key in INTEGER_META:
        return value if type(value) is int and 0 <= value <= 2**63 - 1 else None
    if key in DECIMAL_META:
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,80}(?:\.[0-9]{1,30})?", value):
            return value
        return (
            value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
        )
    if key == "traitType":
        return value if value in ("Model", "Backdrop", "Symbol") else None
    if key == "updatedAt":
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.isoformat() if parsed.tzinfo else None
        except (ValueError, AttributeError):
            return None
    if key == "value":
        return (
            value
            if isinstance(value, str)
            and len(value) <= 256
            and not re.search(r"https?://|initData|authorization|tgWebApp|query_id=", value, re.I)
            else None
        )
    if isinstance(value, dict):
        return {
            child_key: safe_metadata(child, child_key)
            for child_key, child in value.items()
            if child_key in META_KEYS
        }
    if isinstance(value, list):
        return [safe_metadata(child) for child in value[:2000] if isinstance(child, dict)]
    return None


def metadata_fact(
    body, source_collection_id: str, at: datetime, endpoint: str, kind: str, bucket: int
):
    clean = safe_metadata(body)
    return {
        "source": "getgems",
        "kind": kind,
        "record_key": digest([bucket, source_collection_id, clean]),
        "source_asset_id": None,
        "source_collection_id": source_collection_id,
        "observed_at": at,
        "ingested_at": utcnow(),
        "event_at": None,
        "payload": {
            "contract": "getgems-readapi-evidence-v1",
            "endpoint": endpoint,
            "provider_reported": True,
            "execution_confirmed": False,
            "learning_sale_label_eligible": False,
            "complete": False,
            "aggregate_basis": "provider_reported_aggregate_not_verified_market_volume",
            "data": clean,
        },
    }


def event_time(row: dict, at: datetime) -> datetime:
    value = row.get("time")
    if not isinstance(value, str):
        raise ValueError("event_time_missing")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed > at:
        raise ValueError("event_clock_invalid")
    stamp = row.get("timestamp")
    if stamp is not None and (
        isinstance(stamp, bool)
        or not isinstance(stamp, int)
        or abs(stamp - int(parsed.timestamp() * 1000)) > 1
    ):
        raise ValueError("event_timestamp_disagrees")
    return parsed.astimezone(UTC)


def history_fact(row: dict, at: datetime, endpoint: str) -> dict:
    clean = safe_item(row)
    data = clean.get("typeData")
    if not isinstance(data, dict) or data.get("type") not in EVENTS:
        raise ValueError("unknown_history_event")
    kind = data["type"]
    occurred = event_time(clean, at)
    if not isinstance(clean.get("address"), str) or not isinstance(
        clean.get("collectionAddress"), str
    ):
        raise ValueError("history_identity_missing")
    # Transaction refs are provider-reported, never independently verified receipts.
    native_key = [
        clean["address"],
        clean.get("hash"),
        clean.get("lt"),
        kind,
    ]
    if not clean.get("hash") or not clean.get("lt"):
        # Weak IDs deliberately coalesce ambiguous same-asset/same-time events;
        # a provider price/currency correction must never become a new sale.
        native_key += [clean.get("time")]
    provider_event_key = digest(native_key)
    # Pseudonymous provider counterparties, never raw wallets in normal payloads.
    actors = {}
    raw_data = row.get("typeData", {}) if kind == "sold" else {}
    for raw_key, safe_key in (
        ("oldOwner", "provider_seller_key"),
        ("newOwner", "provider_buyer_key"),
    ):
        normalized = native_address(raw_data.get(raw_key))
        if normalized:
            actors[safe_key] = digest(["getgems-provider-counterparty-v1", normalized])
    return {
        "source": "getgems",
        "kind": "history_" + kind,
        "record_key": digest([provider_event_key, clean, actors])
        if actors
        else digest([provider_event_key, clean]),
        "source_asset_id": clean["address"],
        "source_collection_id": clean["collectionAddress"],
        "observed_at": at,
        "ingested_at": utcnow(),
        "event_at": occurred,
        "payload": {
            **actors,
            "contract": "getgems-readapi-evidence-v1",
            "endpoint": endpoint,
            "record_id_basis": "provider_transaction_refs_or_content_fingerprint",
            "provider_event_key": provider_event_key,
            "weak_event_identity": not bool(clean.get("hash") and clean.get("lt")),
            "provider_reported": True,
            "execution_confirmed": False,
            "learning_sale_label_eligible": False,
            "price_basis": "provider_reported_native_event_price_not_independent_receipt",
            "complete": False,
            "data": clean,
        },
    }


def quote_fact(row: dict, at: datetime, endpoint: str, kind: str, bucket: int) -> dict:
    clean = safe_item(row)
    asset = clean.get("address") or clean.get("nftAddress")
    collection = clean.get("collectionAddress")
    if not isinstance(collection, str) or not clean:
        raise ValueError("quote_identity_missing")
    return {
        "source": "getgems",
        "kind": kind,
        "record_key": digest([bucket, clean]),
        "source_asset_id": asset,
        "source_collection_id": collection,
        "observed_at": at,
        "ingested_at": utcnow(),
        "event_at": None,
        "payload": {
            "contract": "getgems-readapi-evidence-v1",
            "endpoint": endpoint,
            "provider_reported": True,
            "execution_confirmed": False,
            "learning_sale_label_eligible": False,
            "complete": False,
            "data": clean,
        },
    }


async def store(sessions, rows: list[dict]) -> int:
    async with sessions.begin() as session:
        for row in rows:
            alias = await session.scalar(
                select(CollectionAlias).where(
                    CollectionAlias.source == "getgems",
                    CollectionAlias.source_collection_id == row["source_collection_id"],
                    CollectionAlias.created_at <= row["observed_at"],
                )
            )
            row["collection_id"] = alias.collection_id if alias else None
            gift_id = None
            if row["source_asset_id"]:
                gift_id = await session.scalar(
                    select(GiftAlias.gift_id).where(
                        GiftAlias.source == "getgems",
                        GiftAlias.source_gift_id == row["source_asset_id"],
                    )
                )
            body = row["payload"]["data"]
            name = body.get("name") if isinstance(body, dict) else None
            match = NAME.fullmatch(name) if isinstance(name, str) else None
            if gift_id is None and alias and match:
                gift_id = await session.scalar(
                    select(Gift.id)
                    .join(CollectionRow, CollectionRow.id == Gift.collection_id)
                    .where(
                        Gift.collection_id == alias.collection_id,
                        Gift.number == int(match[2]),
                        Gift.collection_verified.is_(True),
                        CollectionRow.name == match[1],
                    )
                )
            row["gift_id"] = gift_id
            if gift_id is not None:
                gift = await session.get(Gift, gift_id)
                canonical_name = (
                    await session.scalar(
                        select(CollectionRow.name).where(CollectionRow.id == gift.collection_id)
                    )
                    if gift
                    else None
                )
                if (
                    not gift
                    or not alias
                    or gift.collection_id != alias.collection_id
                    or (match and (gift.number != int(match[2]) or canonical_name != match[1]))
                ):
                    row["gift_id"] = None
                    row["payload"]["canonical_identity_conflict"] = True
                    gift_id = None
            row["payload"]["canonical_identity_resolved"] = gift_id is not None
            row["ingested_at"] = utcnow()
        return await persist_market_evidence(session, rows)


async def read_page(adapter: GetgemsAdapter, endpoint: str, **params):
    result = await adapter.client.read(endpoint, limit=100, **params)
    if result["status"] != "OK":
        raise ReadBlocked(result["status"])
    return page(result["payload"], limit=100)


BLOCKING_CODES = frozenset(("AUTH_KEY_REQUIRED", "AUTH_REJECTED", "ACCESS_DENIED", "RATE_LIMITED"))


class ReadBlocked(Exception):
    def __init__(self, code):
        self.code = (
            code
            if isinstance(code, str) and re.fullmatch(r"[A-Z_]{1,64}", code)
            else "READ_UNAVAILABLE"
        )
        super().__init__(self.code)


async def save_rate_state(adapter, sessions):
    async with sessions.begin() as session:
        await save_market_checkpoint(
            session, "getgems", "rate", adapter.client.rate_state(), utcnow()
        )


async def history_scope(
    adapter: GetgemsAdapter,
    sessions,
    cfg: Settings,
    scope: str,
    endpoint: str,
    at: datetime,
    *,
    types: tuple[str, ...] | None = None,
    initial_window: tuple[int, int] | None = None,
) -> dict:
    async with sessions() as session:
        saved = await session.get(MarketplaceCheckpoint, ("getgems", scope))
        prior = dict(saved.state) if saved else {}
    upper = prior.get("max_time") or int(at.timestamp() * 1000)
    lower = (
        prior.get("min_time")
        or prior.get("watermark")
        or int((at - timedelta(days=cfg.getgems_history_lookback_days)).timestamp() * 1000)
    )
    if not prior and initial_window is not None:
        lower, upper = initial_window
    if prior.get("requested_types") not in (None, list(types) if types else None):
        raise ValueError("history_checkpoint_types_conflict")
    if scope == "history:global_durable" and not prior:
        # Live audit: 210 events / 10m required three pages. Start a declared
        # closed 10m interval, rather than silently claiming a seven-day backfill.
        lower = int((at - timedelta(minutes=10)).timestamp() * 1000)
    cursor = prior.get("after")
    seen = set()
    added = rejected = pages = 0
    ended = False
    completed = prior.get("completed_through")
    blocked_reason = None
    for _ in range(cfg.getgems_pages_per_scope):
        if cursor and cursor in seen:
            raise ValueError("history_cursor_loop")
        if cursor:
            seen.add(cursor)
        params = {"after": cursor, "min_time": lower, "max_time": upper}
        if types:
            params["types"] = list(types)
        items, following = await read_page(adapter, endpoint, **params)
        now = utcnow()
        facts = []
        page_rejected = 0
        rejection_digests: list[str] = []
        for item in items:
            try:
                if endpoint != "/v1/nfts/history/gifts" and (
                    item.get("collectionAddress") != endpoint.rsplit("/", 1)[-1]
                ):
                    raise ValueError("history_collection_conflict")
                fact = history_fact(item, now, endpoint)
                if types and fact["kind"] not in {"history_" + kind for kind in types}:
                    raise ValueError("history_unrequested_type")
                if (
                    initial_window is not None
                    and not lower <= int(fact["event_at"].timestamp() * 1000) <= upper
                ):
                    raise ValueError("history_window_conflict")
                facts.append(fact)
            except (ValueError, KeyError, TypeError):
                rejected += 1
                page_rejected += 1
                if len(rejection_digests) < 20:
                    rejection_digests.append(digest(item))
        added += await store(sessions, facts)
        pages += 1
        if page_rejected:
            # Never skip a malformed event by committing the next cursor. Valid facts
            # are append-only/idempotent; retry this same fixed page after repair.
            blocked_reason = "HISTORY_RECORDS_REJECTED"
            state = {
                **prior,
                "coverage_start": prior.get("coverage_start", lower),
                "requested_types": list(types) if types else None,
                "watermark": prior.get("watermark"),
                "completed_through": completed,
                "min_time": lower,
                "max_time": upper,
                "after": cursor,
                "partial": True,
                "blocked_reason": blocked_reason,
                "rejected": page_rejected,
                "rejection_digests": rejection_digests,
                "last_attempt_at": now.isoformat(),
            }
            async with sessions.begin() as session:
                await save_market_checkpoint(session, "getgems", scope, state, now)
            break
        if following and following in seen:
            raise ValueError("history_cursor_loop")
        cursor = following
        ended = cursor is None
        overlap = getattr(cfg, "getgems_history_overlap_seconds", 60) * 1000
        completed = upper if ended else completed
        state = {
            "coverage_start": prior.get("coverage_start", lower),
            "requested_types": list(types) if types else None,
            "provider_window_exhausted": ended,
            "watermark": max(1, upper - overlap) if ended else prior.get("watermark"),
            "completed_through": completed,
            "min_time": None if ended else lower,
            "max_time": None if ended else upper,
            "after": None if ended else cursor,
            "last_success_at": now.isoformat(),
            "partial": True,
            "page_cap_reached": not ended,
            "blocked_reason": None,
        }
        async with sessions.begin() as session:
            await save_market_checkpoint(session, "getgems", scope, state, now)
        if ended:
            break
    return {
        "scope": scope,
        "added": added,
        "rejected": rejected,
        "pages": pages,
        "backfill_pending": not ended,
        "completed_through": completed,
        "blocked_reason": blocked_reason,
    }


async def evidence_cycle(adapter: GetgemsAdapter, sessions, cfg: Settings) -> dict:
    at = utcnow()
    async with sessions() as session:
        saved = await session.get(MarketplaceCheckpoint, ("getgems", "worker"))
        last = dict(saved.state) if saved else {}
        if (
            saved
            and (at - saved.observed_at).total_seconds() < cfg.getgems_evidence_interval_seconds
        ):
            return {"status": "NOT_DUE"}
        active = await verified_settings(session, cfg)
    scopes = active.getgems_collections
    outcomes, added, errors = [], 0, []
    blocked = False
    # A fresh global page avoids starving current evidence during historical backfill.
    endpoint = "/v1/nfts/history/gifts"
    try:
        items, cursor = await read_page(adapter, endpoint)
        facts = []
        rejected = 0
        rejection_reasons: Counter[str] = Counter()
        for item in items:
            try:
                facts.append(history_fact(item, utcnow(), endpoint))
            except (ValueError, KeyError, TypeError):
                rejected += 1
                rejection_reasons["HISTORY_RECORD_INVALID"] += 1
        added += await store(sessions, facts)
        outcomes.append(
            {
                "scope": "global_recent",
                "items": len(items),
                "partial": True,
                "cursor_present": bool(cursor),
                "rejected": rejected,
                "rejection_reasons": dict(rejection_reasons),
            }
        )
        if rejected:
            errors.append("global_history_records_rejected")
    except ReadBlocked as exc:
        errors.append("global_history_" + exc.code.lower())
        blocked = exc.code in BLOCKING_CODES
        if blocked:
            await save_rate_state(adapter, sessions)
    except Exception:
        errors.append("global_history_read_unavailable")
    if (cfg.getgems_liquidity_enabled or cfg.getgems_liquidity_shadow_enabled) and not blocked:
        try:
            outcome = await history_scope(
                adapter, sessions, cfg, "history:global_durable", "/v1/nfts/history/gifts", at
            )
            added += outcome["added"]
            outcomes.append(outcome)
            if outcome["rejected"]:
                errors.append("global_durable_records_rejected")
        except ReadBlocked as exc:
            errors.append("global_durable_" + exc.code.lower())
            blocked = exc.code in BLOCKING_CODES
            if blocked:
                await save_rate_state(adapter, sessions)
        except Exception:
            errors.append("global_durable_read_unavailable")
    if (cfg.getgems_liquidity_enabled or cfg.getgems_liquidity_shadow_enabled) and not blocked:
        async with sessions() as session:
            backfill = await session.get(
                MarketplaceCheckpoint, ("getgems", "history:calibration_sold_24h")
            )
        if not backfill or not backfill.state.get("provider_window_exhausted"):
            upper = at.replace(minute=0, second=0, microsecond=0)
            try:
                outcome = await history_scope(
                    adapter,
                    sessions,
                    cfg,
                    "history:calibration_sold_24h",
                    "/v1/nfts/history/gifts",
                    at,
                    types=("sold",),
                    initial_window=(
                        int((upper - timedelta(days=1)).timestamp() * 1000),
                        int(upper.timestamp() * 1000),
                    ),
                )
                added += outcome["added"]
                outcomes.append(outcome)
                if outcome["rejected"]:
                    errors.append("calibration_history_records_rejected")
            except ReadBlocked as exc:
                errors.append("calibration_history_" + exc.code.lower())
                blocked = exc.code in BLOCKING_CODES
                if blocked:
                    await save_rate_state(adapter, sessions)
            except Exception:
                errors.append("calibration_history_read_unavailable")
    for scope in [] if blocked else scopes:
        endpoint = "/v1/collection/history/" + scope.source_collection_id
        try:
            outcome = await history_scope(
                adapter, sessions, cfg, "history:" + scope.source_collection_id, endpoint, at
            )
            added += outcome["added"]
            outcomes.append(outcome)
        except ReadBlocked as exc:
            errors.append("collection_history_" + exc.code.lower())
            if exc.code in BLOCKING_CODES:
                blocked = True
                await save_rate_state(adapter, sessions)
                break
        except Exception:
            errors.append("collection_history_read_unavailable")
    bucket = int(at.timestamp()) // 300
    extras_due = last.get("extras_bucket") != bucket and not blocked
    if extras_due:
        # Preserve unresolved/auction/token quotes too; never turn them into canonical asks.
        endpoint = "/v1/nfts/offchain/on-sale/gifts"
        try:
            items, _ = await read_page(adapter, endpoint)
            facts = []
            for item in items:
                try:
                    facts.append(quote_fact(item, utcnow(), endpoint, "listing_quote", bucket))
                except (ValueError, KeyError, TypeError):
                    pass
            added += await store(sessions, facts)
        except ReadBlocked as exc:
            errors.append("global_quote_" + exc.code.lower())
            if exc.code in BLOCKING_CODES:
                blocked = True
                await save_rate_state(adapter, sessions)
        except Exception:
            errors.append("global_quote_read_unavailable")
        for scope in [] if blocked else scopes:
            endpoint = "/v1/offers/collection/" + scope.source_collection_id
            try:
                items, _ = await read_page(adapter, endpoint)
                facts = []
                for item in items:
                    if item.get("collectionAddress") != scope.source_collection_id:
                        errors.append("offer_collection_conflict")
                        continue
                    facts.append(quote_fact(item, utcnow(), endpoint, "offer_quote", bucket))
                added += await store(sessions, facts)
            except ReadBlocked as exc:
                errors.append("collection_offers_" + exc.code.lower())
                if exc.code in BLOCKING_CODES:
                    blocked = True
                    await save_rate_state(adapter, sessions)
                    break
            except Exception:
                errors.append("collection_offers_read_unavailable")
    metadata_bucket = int(at.timestamp()) // 3600
    metadata_due = last.get("metadata_bucket") != metadata_bucket and not blocked
    if metadata_due:
        for scope in scopes:
            if blocked:
                break
            for route, kind in (
                ("stats", "collection_stats"),
                ("attributes", "collection_attributes"),
            ):
                endpoint = "/v1/collection/" + route + "/" + scope.source_collection_id
                try:
                    result = await adapter.client.read(endpoint)
                    if result["status"] in BLOCKING_CODES:
                        blocked = True
                        errors.append("collection_metadata_" + result["status"].lower())
                        await save_rate_state(adapter, sessions)
                        break
                    payload = result.get("payload")
                    if (
                        result["status"] != "OK"
                        or not isinstance(payload, dict)
                        or payload.get("success") is not True
                        or not isinstance(payload.get("response"), dict)
                    ):
                        raise ValueError("metadata_unavailable")
                    added += await store(
                        sessions,
                        [
                            metadata_fact(
                                payload["response"],
                                scope.source_collection_id,
                                utcnow(),
                                endpoint,
                                kind,
                                metadata_bucket,
                            )
                        ],
                    )
                except Exception:
                    errors.append("collection_metadata_read_unavailable")
    # Local append-only identity knowledge is independent of provider execution.
    from app.getgems_resolution import reconcile_late_candidates

    resolutions_created = 0
    try:
        async with sessions.begin() as session:
            # The bounded 200-candidate DB-only pass also runs on small VPS hosts.
            # Allow cold-cache IO without weakening canonical verification rules.
            await session.execute(text("SET LOCAL statement_timeout='15000ms'"))
            resolutions_created = await reconcile_late_candidates(session, utcnow())
    except Exception:
        errors.append("late_identity_resolution_unavailable")
    visual_state = {"status": "DISABLED"}
    if cfg.flip_visual_enabled:
        try:
            from app.flip.enrichment import enrich_one

            visual_state = await enrich_one(adapter, sessions)
        except Exception:
            visual_state = {"status": "IMAGE_RESOLUTION_UNAVAILABLE_RETRY_NEXT_CYCLE"}
    summary = {
        "visual_enrichment": visual_state,
        "late_identity_events_created": resolutions_created,
        "status": "PARTIAL" if not errors else "DEGRADED",
        "added": added,
        "scopes": outcomes,
        "errors": errors,
        "last_success_at": at.isoformat() if outcomes else last.get("last_success_at"),
        "extras_bucket": bucket if extras_due else last.get("extras_bucket"),
        "metadata_bucket": metadata_bucket if metadata_due else last.get("metadata_bucket"),
        "rate_state": adapter.client.rate_state(),
        "complete": False,
        "trading_enabled": False,
        "execution_confirmed": False,
    }
    if (cfg.getgems_liquidity_enabled or cfg.getgems_liquidity_shadow_enabled) and not blocked:
        from app.getgems_flow.service import enrich

        try:
            summary["liquidity_enrichment"] = await enrich(adapter, sessions, cfg)
        except Exception:
            summary["liquidity_enrichment"] = {"status": "READ_UNAVAILABLE"}
    async with sessions.begin() as session:
        await save_market_checkpoint(session, "getgems", "worker", summary, utcnow())
        session.add(
            SystemEvent(
                source="getgems",
                kind="getgems_evidence_cycle",
                observed_at=utcnow(),
                details={k: v for k, v in summary.items() if k != "rate_state"},
            )
        )
    return summary


async def run_evidence(adapter: GetgemsAdapter, sessions, engine, cfg: Settings):
    # The existing supervisor owns this task; a DB lock excludes duplicate workers.
    while True:
        try:
            async with engine.begin() as guard:
                acquired = await guard.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK}
                )
                if acquired:
                    await evidence_cycle(adapter, sessions, cfg)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # Retry independently; never log credentials or exception bodies.
        await asyncio.sleep(min(30, cfg.getgems_evidence_interval_seconds))


def router(sessions, cfg: Settings) -> APIRouter:
    routes = APIRouter(prefix="/getgems", tags=["Getgems read-only evidence"])

    def cutoff(value):
        at = value or utcnow()
        if at.tzinfo is None or at > utcnow():
            raise HTTPException(422, "invalid_as_of")
        return at

    async def load_status(as_of: datetime | None = None, *, background: bool = False):
        at = cutoff(as_of)
        try:
            async with asyncio.timeout(60 if background else 10), sessions.begin() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                counts = (
                    await session.execute(
                        select(
                            MarketplaceEvidence.kind,
                            func.count(),
                            func.max(MarketplaceEvidence.observed_at),
                            func.count(MarketplaceEvidence.gift_id),
                        )
                        .where(
                            MarketplaceEvidence.source == "getgems",
                            MarketplaceEvidence.observed_at <= at,
                            MarketplaceEvidence.ingested_at <= at,
                        )
                        .group_by(MarketplaceEvidence.kind)
                    )
                ).all()
                state = await session.get(MarketplaceCheckpoint, ("getgems", "worker"))
                mappings = await session.scalar(
                    select(func.count())
                    .select_from(CollectionAlias)
                    .where(CollectionAlias.source == "getgems", CollectionAlias.created_at <= at)
                )
                mapped = sum(r[3] for r in counts)
                distinct_sold = await session.scalar(
                    select(
                        func.count(
                            func.distinct(
                                MarketplaceEvidence.payload["provider_event_key"].as_string()
                            )
                        )
                    ).where(
                        MarketplaceEvidence.source == "getgems",
                        MarketplaceEvidence.kind == "history_sold",
                        MarketplaceEvidence.observed_at <= at,
                        MarketplaceEvidence.ingested_at <= at,
                    )
                )
            payload = state.state if state and state.observed_at <= at else {}
            latest = max((r[2] for r in counts), default=None)
            return {
                "as_of": at,
                "enabled": cfg.getgems_enabled,
                "state": payload.get("status", "NOT_STARTED"),
                "verified_scopes": mappings or 0,
                "records": sum(r[1] for r in counts),
                "mapped_records": mapped or 0,
                "record_counts": {r[0]: r[1] for r in counts},
                "provider_reported_sold": distinct_sold or 0,
                "confirmed_executions": 0,
                "complete": False,
                "latest_observed_at": latest,
                "freshness_seconds": (at - latest).total_seconds() if latest else None,
                "last_success_at": payload.get("last_success_at"),
                "errors": payload.get("errors", []),
                "special_gift_api_used": False,
                "marketplace_write_enabled": False,
                "learning": {
                    "asks": "verified_canonical_snapshots_only",
                    "sale_labels": "unavailable_until_independent_receipt_validation",
                },
            }
        except Exception:
            raise HTTPException(503, "getgems_status_unavailable") from None

    status_cache = StatusCache(ttl_seconds=120, load_timeout_seconds=60, refresh_ahead_seconds=60)

    @routes.get("/status")
    async def status(as_of: datetime | None = None):
        if as_of is not None:
            return await load_status(as_of)
        try:
            return await status_cache.get(lambda at: load_status(at, background=True))
        except StatusReadUnavailable:
            raise HTTPException(503, "status_read_model_unavailable") from None

    @routes.get("/evidence")
    async def evidence(
        as_of: datetime | None = None,
        kind: str | None = None,
        source_event_id: UUID | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ):
        at = cutoff(as_of)
        async with sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            statement = select(MarketplaceEvidence).where(
                MarketplaceEvidence.source == "getgems",
                MarketplaceEvidence.observed_at <= at,
                MarketplaceEvidence.ingested_at <= at,
            )
            if kind:
                statement = statement.where(MarketplaceEvidence.kind == kind)
            if source_event_id is not None:
                statement = statement.where(MarketplaceEvidence.id == source_event_id)
            rows = (
                await session.scalars(
                    statement.order_by(
                        MarketplaceEvidence.observed_at.desc(), MarketplaceEvidence.id
                    ).limit(limit)
                )
            ).all()
            from app.getgems_resolution import resolutions_as_of

            identities = await resolutions_as_of(session, rows, at)
        return {
            "as_of": at,
            "complete": False,
            "items": [
                {
                    "id": str(r.id),
                    "kind": r.kind,
                    "gift_id": str(r.gift_id) if r.gift_id else None,
                    "collection_id": r.collection_id,
                    "observed_at": r.observed_at,
                    "ingested_at": r.ingested_at,
                    "event_at": r.event_at,
                    "evidence": r.payload,
                    "identity_knowledge": identities[r.id],
                }
                for r in rows
            ],
        }

    return routes
