"""Manual bounded DB-only Getgems calibration; never activates policy or polls providers."""

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select, text, tuple_
from sqlalchemy.exc import SQLAlchemyError

from app.domain import utcnow
from app.flip.repository import append_artifact
from app.flip.storage import FlipArtifact
from app.getgems_flow.calibration import HourCoverage, OfferObservation, calibrate
from app.getgems_flow.context import applicable_offers
from app.getgems_flow.metrics import distribution
from app.models import MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import save_market_checkpoint

VERSION = "getgems-empirical-calibration-v1"


class ReadUnavailable(RuntimeError):
    """Expose a safe stage identifier, never driver SQL or bound values."""

    def __init__(self, kind: str):
        allowed = {
            "history_sold",
            "collection_registry",
            "nft_metadata",
            "listing_quote",
            "offer_quote",
            "history_cancelSale",
            "checkpoint",
        }
        self.kind = kind if kind in allowed else "UNKNOWN"
        super().__init__("RESEARCH_READ_UNAVAILABLE:" + self.kind)


def research_start(checkpoints, cutoff):
    """Declared source window does not imply completion, even if backfill is pending."""
    start = cutoff.astimezone(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=24)
    typed = next(
        (
            r
            for r in checkpoints
            if r.scope == "history:calibration_sold_24h" and r.observed_at <= cutoff
        ),
        None,
    )
    lower = typed.state.get("coverage_start") if typed else None
    if type(lower) is int:
        try:
            declared = datetime.fromtimestamp(lower / 1000, UTC)
            if declared < cutoff:
                start = declared
        except (ValueError, OverflowError, OSError):
            pass
    return max(cutoff - timedelta(days=7), start)


async def _read(sessions, kind, cutoff, *, cap=2000, pages=None, since=None, event_since=None):
    """Index-prefix source/kind then clock keyset, independent five-second transactions."""
    if cap < 1 or cap > 15000:
        raise ValueError("bounded_reader_cap_required")
    if pages is None:
        pages = (cap + 499) // 500
    if not 1 <= pages <= 30:
        raise ValueError("bounded_reader_pages_required")
    lower = max(cutoff - timedelta(days=7), since or cutoff - timedelta(days=7))
    if lower.tzinfo is None or cutoff.tzinfo is None or lower > cutoff:
        raise ValueError("invalid_reader_window")
    rows, cursor = [], None
    page_size = min(500, cap)
    for _ in range(pages):
        query = select(MarketplaceEvidence).where(
            MarketplaceEvidence.source == "getgems",
            MarketplaceEvidence.kind == kind,
            MarketplaceEvidence.observed_at >= lower,
            MarketplaceEvidence.observed_at <= cutoff,
            MarketplaceEvidence.ingested_at <= cutoff,
        )
        if event_since is not None:
            query = query.where(MarketplaceEvidence.event_at >= event_since)
        if cursor is not None:
            query = query.where(
                tuple_(
                    MarketplaceEvidence.observed_at,
                    MarketplaceEvidence.ingested_at,
                    MarketplaceEvidence.id,
                )
                < cursor
            )
        query = query.order_by(
            MarketplaceEvidence.observed_at.desc(),
            MarketplaceEvidence.ingested_at.desc(),
            MarketplaceEvidence.id.desc(),
        ).limit(page_size)
        try:
            async with sessions.begin() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await session.execute(text("SET LOCAL statement_timeout='5000ms'"))
                batch = list((await session.scalars(query)).all())
        except (SQLAlchemyError, TimeoutError):
            raise ReadUnavailable(kind) from None
        rows.extend(batch)
        if len(batch) < page_size:
            return rows, False
        if len(rows) >= cap:
            return rows[:cap], True
        last = batch[-1]
        cursor = (last.observed_at, last.ingested_at, last.id)
    return rows, True


def coverage_certificates(checkpoints, registry, currency, cutoff):
    """Union certified contiguous intervals; never infer an absence from an open cursor."""
    intervals = []
    evidence = []
    for checkpoint in checkpoints:
        if checkpoint.observed_at > cutoff:
            continue
        state = checkpoint.state
        typed = checkpoint.scope == "history:calibration_sold_24h"
        if typed and (
            state.get("requested_types") != ["sold"]
            or state.get("provider_window_exhausted") is not True
        ):
            continue
        if not typed and checkpoint.scope != "history:global_durable":
            continue
        lower, upper = state.get("coverage_start"), state.get("completed_through")
        if type(lower) is not int or type(upper) is not int or lower >= upper:
            continue
        try:
            start = datetime.fromtimestamp(lower / 1000, UTC)
            end = datetime.fromtimestamp(upper / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            continue
        if end > checkpoint.observed_at:
            continue
        intervals.append((start, end, checkpoint.observed_at))
        evidence.append(checkpoint.scope + ":" + checkpoint.observed_at.isoformat())
    intervals.sort()
    merged: list[tuple[datetime, datetime, datetime]] = []
    for start, end, known in intervals:
        if merged and start <= merged[-1][1]:
            old = merged.pop()
            merged.append((old[0], max(old[1], end), max(old[2], known)))
        else:
            merged.append((start, end, known))
    certificates = []
    for start, end, known in merged:
        hour = start.replace(minute=0, second=0, microsecond=0)
        if hour < start:
            hour += timedelta(hours=1)
        while hour + timedelta(hours=1) <= min(end, cutoff):
            if hour >= cutoff - timedelta(days=7):
                for collection in registry:
                    certificates.append(
                        HourCoverage(
                            collection,
                            currency,
                            hour,
                            known,
                            known,
                            True,
                            "checkpoint:" + "|".join(evidence),
                        )
                    )
            hour += timedelta(hours=1)
    return tuple(certificates), evidence


async def research_snapshot(sessions, cfg, cutoff=None):
    from app.adapters.getgems_read import ADDRESS
    from app.getgems_flow.service import attributes, candidate, clean, domain, event

    at = cutoff or utcnow()
    if at.tzinfo is None or at > utcnow():
        raise ValueError("invalid_research_cutoff")
    try:
        async with sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='5000ms'"))
            checkpoints = list(
                (
                    await session.scalars(
                        select(MarketplaceCheckpoint).where(
                            MarketplaceCheckpoint.source == "getgems",
                            MarketplaceCheckpoint.scope.in_(
                                (
                                    "history:calibration_sold_24h",
                                    "history:global_durable",
                                    "liquidity_enrichment",
                                )
                            ),
                            MarketplaceCheckpoint.observed_at <= at,
                        )
                    )
                ).all()
            )
    except (SQLAlchemyError, TimeoutError):
        raise ReadUnavailable("checkpoint") from None
    start = research_start(checkpoints, at)
    kinds = (
        "history_sold",
        "collection_registry",
        "nft_metadata",
        "listing_quote",
        "offer_quote",
        "history_cancelSale",
    )
    loaded, capped = {}, {}
    for kind in kinds:
        cap, pages = (15000, 30) if kind == "history_sold" else (2000, 4)
        since = (
            at - timedelta(seconds=cfg.analytics_stale_seconds)
            if kind in ("listing_quote", "offer_quote", "history_cancelSale")
            else None
        )
        if kind == "history_sold":
            since = start
        loaded[kind], capped[kind] = await _read(
            sessions,
            kind,
            at,
            cap=cap,
            pages=pages,
            since=since,
            event_since=(since if kind in ("history_cancelSale", "history_sold") else None),
        )
    registry = sorted(
        {
            r.source_collection_id
            for r in loaded["collection_registry"]
            if r.source_collection_id
            and ADDRESS.fullmatch(r.source_collection_id)
            and r.payload.get("data", {}).get("address") == r.source_collection_id
        }
    )
    meta: dict[str, MarketplaceEvidence] = {}
    for row in loaded["nft_metadata"]:
        if row.source_asset_id:
            meta.setdefault(row.source_asset_id, row)
    for row in loaded["listing_quote"]:
        if not row.source_asset_id or not row.source_collection_id:
            continue
        if not attributes(row, row.source_asset_id, row.source_collection_id, at):
            continue
        previous = meta.get(row.source_asset_id)
        if previous is None or (
            previous.source_collection_id == row.source_collection_id
            and previous.source_asset_id == row.source_asset_id
            and max(previous.observed_at, previous.ingested_at)
            < max(row.observed_at, row.ingested_at)
        ):
            meta[row.source_asset_id] = row
    events = []
    rejected: Counter[str] = Counter()
    for row in loaded["history_sold"]:
        if row.source_collection_id not in registry:
            rejected["UNREGISTERED_COLLECTION"] += 1
            continue
        if not row.source_asset_id or not row.event_at:
            rejected["MISSING_NATIVE_ID_OR_EVENT_CLOCK"] += 1
            continue
        try:
            events.append(event(row, meta, at))
        except (ValueError, KeyError, TypeError):
            rejected["INVALID_EVENT"] += 1
    certificates, checkpoint_ids = coverage_certificates(checkpoints, registry, "TON", at)
    quotes, offer_contexts = [], []
    per_asset_offers = {}
    quote_seen = set()
    lifecycle = [*loaded["history_sold"], *loaded["history_cancelSale"]]
    metadata_ids = {str(meta[e.asset].id) for e in events if e.attributes and e.asset in meta}
    for row in loaded["listing_quote"]:
        if row.source_asset_id in quote_seen:
            continue
        quote_seen.add(row.source_asset_id)
        if row.source_collection_id not in registry:
            continue
        item, reason = candidate(
            row, meta.get(row.source_asset_id), at, cfg.analytics_stale_seconds, lifecycle
        )
        if item is None:
            rejected[reason or "UNKNOWN_QUOTE_REJECTION"] += 1
            continue
        quotes.append(item)
        metadata = meta.get(item.asset)
        attrs = attributes(metadata, item.asset, item.collection, at)
        if metadata and attrs:
            metadata_ids.add(str(metadata.id))
        asset_domain = domain(row.payload.get("data", {}), metadata)
        context = applicable_offers(
            loaded["offer_quote"],
            item,
            at,
            cfg.analytics_stale_seconds,
            attributes=attrs,
            is_offchain=asset_domain,
            coverage_complete=False,
        )
        per_asset_offers[item.asset] = {
            "collection": item.collection,
            "applicable_count": context["count_observed_applicable"],
            "best_buyer_paid": context["best_buyer_paid"],
            "offer_ask_spread": (
                (item.ask - context["best_buyer_paid"]) / item.ask
                if context["best_buyer_paid"] is not None
                else None
            ),
            "rejections": context["rejections"],
        }
        for offer in context["items"]:
            if offer["scope"] != "collection" or offer["attributes"]:
                continue
            offer_contexts.append(
                OfferObservation(
                    item.collection,
                    item.currency,
                    offer["observed_at"],
                    offer["ingested_at"],
                    offer["evidence_id"],
                    offer["fees"]["buyer_paid"],
                    True,
                )
            )
    broad_offers: dict[tuple[str, str], OfferObservation] = {}
    for offer in offer_contexts:
        key = (offer.collection, offer.currency)
        old = broad_offers.get(key)
        if offer.best_offer is not None and (
            old is None or old.best_offer is None or offer.best_offer > old.best_offer
        ):
            broad_offers[key] = offer
    result = calibrate(
        tuple(registry),
        tuple(events),
        tuple(quotes),
        (() if capped["history_sold"] else certificates),
        tuple(broad_offers.values()),
        start=start,
        cutoff=at,
        minimum_closed_bins=24,
        minimum_distinct_assets=max(2, cfg.analytics_min_comparables),
    )
    registry_scan = next((r for r in checkpoints if r.scope == "liquidity_enrichment"), None)
    registry_complete = bool(
        registry_scan
        and registry_scan.state.get("registry_epoch")
        and not registry_scan.state.get("registry_after")
        and not capped["collection_registry"]
    )
    registry_names: dict[str | None, str] = {}
    for record in loaded["collection_registry"]:
        name = record.payload.get("data", {}).get("name")
        if isinstance(name, str):
            registry_names.setdefault(record.source_collection_id, name)
    for collection, row in result["collections"].items():
        row["provider_collection_name"] = registry_names.get(collection)
        members = [
            e
            for e in events
            if e.collection == collection and e.currency == "TON" and start <= e.event_at < at
        ]
        hourly = Counter(
            e.event_at.replace(minute=0, second=0, microsecond=0).isoformat() for e in members
        )
        row["applicable_offer_context_by_nft"] = {
            asset: data
            for asset, data in per_asset_offers.items()
            if data["collection"] == collection
        }
        row["observed_hourly_counts_uncertified"] = dict(sorted(hourly.items()))
        row["observed_hourly_sales"] = {
            "distribution": distribution([Decimal(v) for v in hourly.values()]),
            "scope": "OBSERVED_PARTIAL_NONEMPTY_BINS_NOT_GUARD_INPUT",
            "unobserved_hours": "UNKNOWN",
        }
        row["uncertified_absent_hour_is"] = "UNKNOWN"
        cohorts: dict[tuple[str, str], set[str]] = {}
        for member in members:
            attrs = (
                dict(member.attributes)
                if member.attributes_known_at and member.attributes_known_at <= at
                else {}
            )
            cohort_key = (attrs.get("model"), attrs.get("backdrop"))
            if cohort_key[0] is None or cohort_key[1] is None:
                continue
            cohorts.setdefault((cohort_key[0], cohort_key[1]), set()).add(member.asset)
        row["model_backdrop_cohorts"] = [
            {
                "model": model,
                "backdrop": backdrop,
                "distinct_sold_nfts": len(assets),
                "current_comparable_asks": sum(
                    q.collection == collection and q.model == model and q.backdrop == backdrop
                    for q in quotes
                ),
            }
            for (model, backdrop), assets in sorted(cohorts.items())
        ]
        bounds_reasons = []
        if capped["history_sold"]:
            bounds_reasons.append("SOLD_READER_CAPPED_CERTIFIED_ZERO_UNSOUND")
        if not registry_complete:
            bounds_reasons.append("PROVIDER_REGISTRY_COMPLETENESS_UNPROVEN")
        if capped["listing_quote"] or capped["offer_quote"]:
            bounds_reasons.append("CURRENT_WINDOW_CAP_COLLECTION_COMPLETENESS_UNPROVEN")
        if capped["nft_metadata"] and any(not e.attributes for e in members):
            bounds_reasons.append("METADATA_CAPPED_UNRESOLVED_COLLECTION_COHORTS")
        if capped["history_cancelSale"] and any(q.collection == collection for q in quotes):
            bounds_reasons.append("LIFECYCLE_CAPPED_CURRENT_INVENTORY_UNCERTAIN")
        row["reader_bounds_reasons"] = bounds_reasons
        row["loaded_context_counts"] = {
            kind: sum(r.source_collection_id == collection for r in rows)
            for kind, rows in loaded.items()
        }
        if bounds_reasons:
            row["proposal"] = None
            row["status"] = "INSUFFICIENT_HISTORY"
            row["reasons"] = sorted(set(row["reasons"] + bounds_reasons))
    result["loader"] = {
        "counts": {k: len(v) for k, v in loaded.items()},
        "caps": capped,
        "sold_page_size": 500,
        "sold_max_pages": 30,
        "metadata_registry_max_lookback_days": 7,
        "sold_observed_and_event_window_start": start.isoformat(),
        "current_quote_offer_window_seconds": cfg.analytics_stale_seconds,
        "provider_certified_hours_before_reader_bounds": len(certificates),
        "rejections": dict(rejected),
        "registry_complete": registry_complete,
        "registry_membership_basis": "OBSERVED_OFFICIAL_COLLECTION_REGISTRY",
        "global_recent_sample_is_full_market": False,
        "policy_activated": False,
        "checkpoint_evidence": checkpoint_ids,
        "history_coverage_checkpoints": [
            {
                "scope": r.scope,
                "known_at": r.observed_at.isoformat(),
                **{
                    k: r.state.get(k)
                    for k in (
                        "coverage_start",
                        "completed_through",
                        "provider_window_exhausted",
                        "requested_types",
                        "min_time",
                        "max_time",
                        "blocked_reason",
                    )
                },
            }
            for r in checkpoints
            if r.scope.startswith("history:")
        ],
        "metadata_evidence_ids": sorted(metadata_ids),
        "inventory_coverage": "BOUNDED_PARTIAL",
        "offers_coverage": "BOUNDED_PARTIAL",
    }
    result["status"] = "DESCRIPTIVE_RESEARCH_ONLY" if registry else "REGISTRY_UNKNOWN"
    result.pop("calibration_id", None)
    result["calibration_id"] = sha256(
        json.dumps(result, sort_keys=True, default=str).encode()
    ).hexdigest()
    return clean(result)


async def save_research(sessions, result):
    """Explicit append-only save. Snapshot reads do not persist or activate policy."""
    from app.getgems_flow.service import clean

    at = datetime.fromisoformat(result["observations_cutoff"])
    key = uuid5(NAMESPACE_URL, VERSION + ":" + result["calibration_id"])
    async with sessions.begin() as session:
        await session.execute(text("SET LOCAL statement_timeout='5000ms'"))
        inserted = await append_artifact(
            session, key=key, kind="cycle", version=VERSION, observed_at=at, payload=clean(result)
        )
        await save_market_checkpoint(
            session,
            "getgems",
            "calibration",
            {
                "artifact_id": str(key),
                "calibration_id": result["calibration_id"],
                "observations_cutoff": result["observations_cutoff"],
                "collections": clean(result["collections"]),
                "design_requirements": result["design_requirements"],
                "status": "PROPOSED_REQUIRES_CHRONOLOGICAL_VALIDATION",
                "runtime_freshness_must_clamp_existing_config": True,
                "paper_only": True,
            },
            utcnow(),
        )
        return inserted


async def stored_research(sessions, cutoff=None):
    at = cutoff or utcnow()
    if at.tzinfo is None or at > utcnow():
        raise ValueError("invalid_research_cutoff")
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout='5000ms'"))
        saved = await session.get(MarketplaceCheckpoint, ("getgems", "calibration"))
        if saved and saved.observed_at <= at:
            try:
                key = UUID(saved.state.get("artifact_id", ""))
            except (ValueError, TypeError, AttributeError):
                key = None
            if key:
                current = await session.get(FlipArtifact, key)
                if (
                    current
                    and current.kind == "cycle"
                    and current.version == VERSION
                    and at - timedelta(days=7) <= current.observed_at <= at
                    and current.ingested_at <= at
                ):
                    return current.payload
        row = await session.scalar(
            select(FlipArtifact)
            .where(
                FlipArtifact.kind == "cycle",
                FlipArtifact.version == VERSION,
                FlipArtifact.observed_at >= at - timedelta(days=7),
                FlipArtifact.observed_at <= at,
                FlipArtifact.ingested_at <= at,
            )
            .order_by(
                FlipArtifact.observed_at.desc(),
                FlipArtifact.ingested_at.desc(),
                FlipArtifact.id.desc(),
            )
            .limit(1)
        )
        return row.payload if row else {"status": "UNKNOWN", "as_of": at.isoformat()}
