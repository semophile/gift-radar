"""Native Getgems market projections; existing evidence and immutable artifacts only."""

import asyncio
import json
from collections import Counter
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select, text

from app.adapters.getgems import page
from app.adapters.getgems_read import ADDRESS
from app.adapters.listing_links import listing_link
from app.domain import utcnow
from app.flip.repository import append_artifact
from app.flip.storage import FlipArtifact
from app.getgems import digest, quote_fact, save_rate_state, store
from app.getgems_flow.context import applicable_offers, fee_context, integer
from app.getgems_flow.controls import VERSION as CONTROLS_VERSION
from app.getgems_flow.controls import (
    append_control_outcomes,
    compare_outcomes,
    freeze_controls,
    research_coverage,
)
from app.getgems_flow.metrics import Candidate, DecisionPolicy, Event, amount, decide, project
from app.models import MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import save_market_checkpoint

VERSION = "getgems-liquidity-v1"
LOCK = 719319001
DECISION_CONTEXT_VERSION = "getgems-signal-controls-v3"


def compact_metrics(value):
    """Evidence IDs are frozen in decisions, not duplicated into every read-model window."""
    if isinstance(value, dict):
        return {k: compact_metrics(v) for k, v in value.items() if k != "evidence_ids"}
    if isinstance(value, (tuple, list)):
        return [compact_metrics(v) for v in value]
    return value


def clean(value):
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    return json.loads(json.dumps(value, default=str))


def attributes(row, asset, collection, cutoff):
    if row is None or (
        row.source_asset_id != asset
        or row.source_collection_id != collection
        or max(row.observed_at, row.ingested_at) > cutoff
    ):
        return {}
    data = row.payload.get("data", {})
    if data.get("address", data.get("nftAddress", asset)) != asset:
        return {}
    if data.get("collectionAddress", collection) != collection:
        return {}
    attrs: dict[str, str] = {}
    for item in data.get("attributes", []):
        if not isinstance(item, dict):
            continue
        key = item.get("traitType", item.get("trait_type"))
        value = item.get("value")
        if key in ("Model", "Backdrop", "Symbol") and isinstance(value, str):
            if key in attrs and attrs[key] != value:
                return {}
            attrs[key] = value
    return attrs


def domain(data, metadata=None):
    """Only explicit provider domain or documented NFT kind; never address heuristics."""
    for body in (data, metadata.payload.get("data", {}) if metadata else {}):
        if type(body.get("isOffchain")) is bool:
            return body["isOffchain"]
        if body.get("kind") == "OffchainNft":
            return True
        if body.get("kind") == "CollectionItem":
            return False
    return None


def offer_identity(data, collection, asset=None):
    if data.get("collectionAddress") != collection:
        return False
    native = data.get("nftAddress")
    if data.get("isCollectionOffer") is True:
        return native in (None, "")
    if data.get("isCollectionOffer") is False:
        return (
            isinstance(native, str)
            and bool(ADDRESS.fullmatch(native))
            and (asset is None or native == asset)
        )
    return False


def current_context(item, row, metadata, offer_rows, all_candidates, at, stale_seconds):
    attrs = attributes(metadata, item.asset, item.collection, at)
    bids = applicable_offers(
        offer_rows,
        item,
        at,
        stale_seconds,
        attributes=attrs,
        is_offchain=domain(row.payload.get("data", {}), metadata),
    )
    fees = fee_context(row.payload.get("data", {}).get("sale", {}), listing=True)
    peers = [
        p
        for p in all_candidates
        if p.asset != item.asset
        and (p.collection, p.currency, p.model, p.backdrop)
        == (item.collection, item.currency, item.model, item.backdrop)
        and item.model
        and item.backdrop
    ]
    return {
        "version": DECISION_CONTEXT_VERSION,
        "fees": fees,
        "offers": bids,
        "competition": {
            "observed_exact_cohort": len(peers),
            "observed_cheaper": sum(p.ask < item.ask for p in peers),
            "coverage_complete": False,
        },
        "offer_ask_spread": (item.ask - bids["best_buyer_paid"]) / item.ask
        if bids["best_buyer_paid"] is not None
        else None,
        "offer_net_vs_ask": bids["best_seller_net"] - item.ask
        if bids["best_seller_net"] is not None
        else None,
        "future_exit_net_profit": None,
        "economics_basis": "current_provider_quotes_not_future_realized_profit",
    }


def candidate(row, metadata, cutoff, stale_seconds, lifecycle=()):
    """Validate current fixed-price native quote; later lifecycle closes old asks."""
    asset, collection = row.source_asset_id, row.source_collection_id
    if (
        not asset
        or not collection
        or not ADDRESS.fullmatch(asset)
        or not ADDRESS.fullmatch(collection)
    ):
        return None, "NATIVE_IDENTITY_INVALID"
    if not row.observed_at <= row.ingested_at <= cutoff:
        return None, "QUOTE_KNOWLEDGE_CLOCK_INVALID"
    if (cutoff - row.observed_at).total_seconds() > stale_seconds:
        return None, "STALE_QUOTE"
    data = row.payload.get("data", {})
    if (
        data.get("address", data.get("nftAddress")) != asset
        or data.get("collectionAddress") != collection
    ):
        return None, "QUOTE_IDENTITY_CONFLICT"
    if metadata is not None and (
        metadata.source_asset_id != asset
        or metadata.source_collection_id != collection
        or metadata.payload.get("data", {}).get("address", asset) != asset
        or metadata.payload.get("data", {}).get("collectionAddress", collection) != collection
    ):
        return None, "METADATA_IDENTITY_CONFLICT"
    sale = data.get("sale", {})
    if not isinstance(sale, dict) or sale.get("type") != "FixPriceSale":
        return None, "FIXED_PRICE_REQUIRED"
    currency, price, _ = amount(
        {"currency": sale.get("currency"), "priceNano": sale.get("fullPrice")}
    )
    if not currency or price is None:
        return None, "PRICE_UNIT_UNKNOWN"
    for state in lifecycle:
        if (
            state.source_asset_id == asset
            and state.source_collection_id == collection
            and state.event_at is not None
            and row.observed_at
            <= state.event_at
            <= state.observed_at
            <= state.ingested_at
            <= cutoff
            and state.kind in ("history_sold", "history_cancelSale")
        ):
            return None, "LATER_PROVIDER_LIFECYCLE"
    url, _ = listing_link(data, "getgems", asset, collection)
    attrs = attributes(metadata, asset, collection, cutoff) or attributes(
        row, asset, collection, cutoff
    )
    return Candidate(
        collection,
        asset,
        currency,
        price,
        row.observed_at,
        row.ingested_at,
        url,
        attrs.get("Model"),
        attrs.get("Backdrop"),
    ), None


def controls(target, candidates, cutoff):
    """Freeze causal fresh same-cohort asks, never sale/profit labels."""
    return [
        {
            "source_asset_id": item.asset,
            "source_collection_id": item.collection,
            "ask": str(item.ask),
            "currency": item.currency,
            "observed_at": item.observed_at.isoformat(),
            "ingested_at": item.ingested_at.isoformat(),
            "knowledge_cutoff": cutoff.isoformat(),
            "basis": "observed_ask_control_not_sale",
        }
        for item in candidates
        if item.asset != target.asset
        and item.collection == target.collection
        and item.currency == target.currency
        and item.model == target.model
        and item.backdrop == target.backdrop
        and target.model
        and target.backdrop
        and max(item.observed_at, item.ingested_at) <= cutoff
    ][:20]


def event(row, metadata=None, cutoff=None):
    data = row.payload.get("data", {}).get("typeData", {})
    currency, price, _ = amount(data)
    meta = metadata.get(row.source_asset_id) if metadata else None
    attrs = attributes(
        meta, row.source_asset_id, row.source_collection_id, cutoff or row.ingested_at
    )
    attrs = [(key.lower(), value) for key, value in attrs.items()]
    return Event(
        str(row.id),
        row.payload.get("provider_event_key", row.record_key),
        row.source_collection_id,
        row.source_asset_id,
        row.kind,
        row.event_at,
        row.observed_at,
        row.ingested_at,
        currency,
        price,
        row.payload.get("provider_buyer_key"),
        row.payload.get("provider_seller_key"),
        tuple(attrs),
        max(meta.observed_at, meta.ingested_at) if meta else None,
    )


def offers(rows, collection, currency, cutoff, stale_seconds):
    """Observed offers only. Live finishAt is milliseconds; no unknown bid becomes zero."""
    latest_offers: dict[str, MarketplaceEvidence] = {}
    for row in rows:
        if not row.observed_at <= row.ingested_at <= cutoff:
            continue
        data = row.payload.get("data", {})
        key = data.get("offerAddress")
        if not key:
            continue
        previous = latest_offers.get(key)
        if previous is None or (row.observed_at, row.ingested_at, str(row.id)) > (
            previous.observed_at,
            previous.ingested_at,
            str(previous.id),
        ):
            latest_offers[key] = row
    active = []
    for row in latest_offers.values():
        data = row.payload.get("data", {})
        if row.source_collection_id != collection or data.get("collectionAddress") != collection:
            continue
        expiry = data.get("finishAt")
        if (cutoff - row.observed_at).total_seconds() > stale_seconds:
            continue
        if type(expiry) is not int or expiry <= int(cutoff.timestamp() * 1000):
            continue
        if data.get("currency") != currency:
            continue
        if type(data.get("isCollectionOffer")) is not bool:
            continue
        purchased, quantity = (
            integer(data.get("purchasedQuantity")),
            integer(data.get("maxQuantity")),
        )
        if data["isCollectionOffer"]:
            if purchased is None or quantity is None or purchased >= quantity:
                continue
        if fee_context(data)["status"] != "VERIFIED":
            continue
        _, price, status = amount({"currency": currency, "priceNano": data.get("fullPrice")})
        if price is None:
            continue
        active.append(
            {
                "evidence_id": str(row.id),
                "price": str(price),
                "scope": "collection" if data.get("isCollectionOffer") is True else "nft",
                "source_asset_id": data.get("nftAddress"),
                "attributes": data.get("attributes", []),
                "finish_at_ms": expiry,
                "unit_basis": status,
                "execution_confirmed": False,
            }
        )
    # Attribute-restricted and NFT offers are not universal collection bids.
    generic = [
        Decimal(x["price"]) for x in active if x["scope"] == "collection" and not x["attributes"]
    ]
    return {
        "count_observed_active": len(active),
        "items": active,
        "best_unrestricted_collection_offer": str(max(generic)) if generic else None,
        "coverage_complete": False,
        "missing_is": "UNKNOWN",
    }


async def read_rows(session, kind, cutoff, days=7, cap=10000):
    rows = (
        await session.scalars(
            select(MarketplaceEvidence)
            .where(
                MarketplaceEvidence.source == "getgems",
                MarketplaceEvidence.kind == kind,
                MarketplaceEvidence.observed_at >= cutoff - timedelta(days=days),
                MarketplaceEvidence.observed_at <= cutoff,
                MarketplaceEvidence.ingested_at <= cutoff,
            )
            .order_by(
                MarketplaceEvidence.observed_at.desc(),
                MarketplaceEvidence.ingested_at.desc(),
                MarketplaceEvidence.id.desc(),
            )
            .limit(cap + 1)
        )
    ).all()
    return rows[:cap], len(rows) > cap


async def enrich(adapter, sessions, cfg):
    """Low-priority bounded native registry/metadata/offer reads after history work."""
    if not (
        cfg.getgems_liquidity_enabled or getattr(cfg, "getgems_liquidity_shadow_enabled", False)
    ):
        return {"status": "DISABLED", "paper_only": True}
    at = utcnow()
    async with sessions() as s:
        saved = await s.get(MarketplaceCheckpoint, ("getgems", "liquidity_enrichment"))
        state = dict(saved.state) if saved else {}
        calibration = await s.get(MarketplaceCheckpoint, ("getgems", "calibration"))
    errors = []
    registry_due = at.timestamp() - state.get("registry_epoch", 0) >= 86400
    if registry_due:
        cursor = state.get("registry_after")
        response = await adapter.client.read("/v1/gifts/collections", limit=100, after=cursor)
        if response.get("status") != "OK":
            await save_rate_state(adapter, sessions)
            return {"status": response.get("status"), "errors": ["REGISTRY_UNAVAILABLE"]}
        items, following = page(response["payload"])
        facts = []
        for item in items:
            address = item.get("address")
            if isinstance(address, str) and ADDRESS.fullmatch(address):
                facts.append(
                    quote_fact(
                        {**item, "collectionAddress": address},
                        utcnow(),
                        "/v1/gifts/collections",
                        "collection_registry",
                        int(at.timestamp()) // 86400,
                    )
                )
        await store(sessions, facts)
        state["registry_after"] = following
        if not following:
            state["registry_epoch"] = at.timestamp()
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
        sold, _ = await read_rows(s, "history_sold", at, days=1, cap=200)
        meta, _ = await read_rows(s, "nft_metadata", at, days=7, cap=500)
        known = {r.source_asset_id for r in meta}
    # Rotate one recently active native collection. Canonical mapping is optional.
    collections = list(
        dict.fromkeys(r.source_collection_id for r in sold if r.source_collection_id)
    )
    shortlisted: list[dict] = []
    if collections:
        index = int(state.get("offer_rotation", 0)) % len(collections)
        collection = collections[index]
        state["offer_rotation"] = index + 1
        # Prioritize observed collections whose only missing calibration input
        # is a current offer book. This changes read scheduling, never thresholds.
        polled = state.get("collection_context_polled", {})
        priorities = []
        if calibration and calibration.observed_at <= at:
            for native, row in calibration.state.get("collections", {}).items():
                if row.get("reasons") == ["ACTIVE_OFFER_CONTEXT_UNKNOWN"] or row.get("proposal"):
                    if ADDRESS.fullmatch(native) and at.timestamp() - polled.get(native, 0) >= (
                        cfg.analytics_stale_seconds / 2
                    ):
                        priorities.append(
                            (polled.get(native, 0), -row["observed_provider_sold"], native)
                        )
        if priorities:
            collection = min(priorities)[2]
        state["collection_context_polled"] = {**polled, collection: at.timestamp()}
        for route in ("/v1/nfts/on-sale/", "/v1/nfts/offchain/on-sale/"):
            endpoint = route + collection
            result = await adapter.client.read(endpoint, limit=100)
            if result.get("status") != "OK":
                errors.append("NATIVE_LISTINGS_UNAVAILABLE")
                break
            items, following = page(result["payload"])
            shortlisted.extend(i for i in items if i.get("collectionAddress") == collection)
            await store(
                sessions,
                [
                    quote_fact(i, utcnow(), endpoint, "listing_quote", int(at.timestamp()) // 300)
                    for i in items
                    if i.get("collectionAddress") == collection
                ],
            )
            state["listing_pages_partial"] = bool(following)
        endpoint = "/v1/offers/collection/" + collection
        result = await adapter.client.read(endpoint, limit=100)
        if result.get("status") == "OK":
            items, cursor = page(result["payload"])
            facts = [
                quote_fact(i, utcnow(), endpoint, "offer_quote", int(at.timestamp()) // 300)
                for i in items
                if offer_identity(i, collection)
            ]
            await store(sessions, facts)
            state["offers_partial"] = bool(cursor)
            state["offer_identity_rejected"] = len(items) - len(facts)
            if len(items) != len(facts):
                errors.append("OFFER_IDENTITY_CONFLICT")
            observed = utcnow()
            scope_fact = quote_fact(
                {"collectionAddress": collection},
                observed,
                endpoint,
                "offer_query",
                int(at.timestamp()) // 300,
            )
            scope_fact["payload"]["data"].update(
                scope="collection",
                items_returned=len(items),
                provider_cursor_exhausted=cursor is None,
                active_count=None,
            )
            scope_fact["record_key"] = digest([scope_fact["record_key"], len(items), bool(cursor)])
            await store(sessions, [scope_fact])
        else:
            errors.append("OFFERS_UNAVAILABLE")
        # Candidate-level calls only, onchain contract audited live. Offchain 400
        # remains a documented limitation, never an invented empty offer book.
        onchain = [
            i
            for i in shortlisted
            if domain(i) is False
            and isinstance(i.get("address"), str)
            and ADDRESS.fullmatch(i["address"])
            and isinstance(i.get("sale"), dict)
            and i.get("sale", {}).get("type") == "FixPriceSale"
            and amount(
                {
                    "currency": i.get("sale", {}).get("currency"),
                    "priceNano": i.get("sale", {}).get("fullPrice"),
                }
            )[1]
            is not None
        ]
        if onchain:
            chosen = min(onchain, key=lambda i: Decimal(str(i["sale"]["fullPrice"])))
            asset = chosen["address"]
            endpoint = "/v1/offers/nft/" + asset
            response = await adapter.client.read(endpoint, limit=100)
            state["nft_offer_last_status"] = response.get("status")
            if response.get("status") == "OK":
                items, cursor = page(response["payload"])
                valid = [i for i in items if offer_identity(i, collection, asset)]
                await store(
                    sessions,
                    [
                        quote_fact(i, utcnow(), endpoint, "offer_quote", int(at.timestamp()) // 300)
                        for i in valid
                    ],
                )
                scope_fact = quote_fact(
                    {"collectionAddress": collection, "nftAddress": asset},
                    utcnow(),
                    endpoint,
                    "offer_query",
                    int(at.timestamp()) // 300,
                )
                scope_fact["payload"]["data"].update(
                    scope="nft",
                    items_returned=len(items),
                    provider_cursor_exhausted=cursor is None,
                    active_count=None,
                )
                scope_fact["record_key"] = digest(
                    [scope_fact["record_key"], len(items), bool(cursor)]
                )
                await store(sessions, [scope_fact])
            else:
                errors.append("NFT_OFFERS_UNAVAILABLE")
    assets = list(dict.fromkeys(r.source_asset_id for r in sold if r.source_asset_id not in known))
    for asset in assets[:2]:
        if not ADDRESS.fullmatch(asset):
            continue
        endpoint = "/v1/nft/" + asset
        result = await adapter.client.read(endpoint)
        response = result.get("payload", {})
        data = response.get("response") if isinstance(response, dict) else None
        if result.get("status") != "OK" or not isinstance(data, dict):
            errors.append("METADATA_UNAVAILABLE")
            break
        expected = {r.source_collection_id for r in sold if r.source_asset_id == asset}
        if (
            data.get("address", data.get("nftAddress")) != asset
            or data.get("collectionAddress") not in expected
        ):
            errors.append("METADATA_IDENTITY_CONFLICT")
            continue
        try:
            await store(
                sessions,
                [
                    quote_fact(
                        data, utcnow(), endpoint, "nft_metadata", int(at.timestamp()) // 86400
                    )
                ],
            )
        except (ValueError, TypeError):
            errors.append("METADATA_IDENTITY_UNAVAILABLE")
    state.update(last_at=at.isoformat(), errors=errors)
    async with sessions.begin() as s:
        await save_market_checkpoint(s, "getgems", "liquidity_enrichment", state, utcnow())
    await save_rate_state(adapter, sessions)
    return state


async def cycle(sessions, cfg):
    if not (
        cfg.getgems_liquidity_enabled or getattr(cfg, "getgems_liquidity_shadow_enabled", False)
    ):
        return {"status": "DISABLED", "paper_only": True}
    at = utcnow()
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
        # Actual EXPLAIN uses the existing source/kind/clock index. Fetching
        # 9k scattered heap rows exceeded 5s under load; cap the operational
        # reader instead of raising its timeout or duplicating an index.
        sold, capped = await read_rows(s, "history_sold", at, cap=2000)
        metadata, meta_capped = await read_rows(s, "nft_metadata", at, cap=2000)
        fresh_days = cfg.analytics_stale_seconds / 86400
        quotes, quote_capped = await read_rows(s, "listing_quote", at, days=fresh_days, cap=2000)
        cancelled, cancel_capped = await read_rows(s, "history_cancelSale", at, days=1, cap=2000)
        offer_rows, offers_capped = await read_rows(s, "offer_quote", at, days=fresh_days, cap=2000)
        durable = await s.get(MarketplaceCheckpoint, ("getgems", "history:global_durable"))
        previous_cycle = await s.get(MarketplaceCheckpoint, ("getgems", "liquidity"))
        calibration = await s.get(MarketplaceCheckpoint, ("getgems", "calibration"))
        meta: dict[str, MarketplaceEvidence] = {}
        for row in metadata:
            meta.setdefault(row.source_asset_id, row)
        for row in quotes:
            if row.source_asset_id and attributes(
                row, row.source_asset_id, row.source_collection_id, at
            ):
                previous = meta.get(row.source_asset_id)
                if previous is None or (
                    previous.source_collection_id == row.source_collection_id
                    and max(previous.observed_at, previous.ingested_at)
                    < max(row.observed_at, row.ingested_at)
                ):
                    meta[row.source_asset_id] = row
        events = tuple(
            event(row, meta, at)
            for row in sold
            if row.event_at and row.source_asset_id and row.source_collection_id
        )
        keys = sorted({(e.collection, e.currency) for e in events if e.currency})
        projections = [
            project(
                events,
                collection,
                currency,
                at,
                minimum_sample=cfg.analytics_min_comparables,
                coverage={
                    "complete": False,
                    "capped": capped,
                    "completed_through": durable.state.get("completed_through")
                    if durable
                    else None,
                    "state": "BOUNDED_OBSERVED_PROVIDER_FLOW",
                },
            )
            for collection, currency in keys
        ]
        for projection in projections:
            projection["offer_context"] = offers(
                offer_rows,
                projection["collection"],
                projection["currency"],
                at,
                cfg.analytics_stale_seconds,
            )
        candidates: dict[str, MarketplaceEvidence] = {}
        for row in quotes:
            if row.source_asset_id:
                candidates.setdefault(row.source_asset_id, row)
        lifecycle_by_asset: dict[str | None, list[MarketplaceEvidence]] = {}
        for fact in [*sold, *cancelled]:
            lifecycle_by_asset.setdefault(fact.source_asset_id, []).append(fact)
        valid_candidates = {}
        rejection_reasons: dict[str, int] = {}
        for asset, row in candidates.items():
            item, reason = candidate(
                row,
                meta.get(asset),
                at,
                cfg.analytics_stale_seconds,
                lifecycle_by_asset.get(asset, []),
            )
            if item:
                valid_candidates[asset] = item
            else:
                rejection_reasons[reason] = rejection_reasons.get(reason, 0) + 1
        decisions = []
        decision_payloads = []
        watch = 0
        policy = None
        if cfg.getgems_liquidity_policy:
            policy = DecisionPolicy(
                **{
                    **cfg.getgems_liquidity_policy,
                    "minimum_discount": Decimal(
                        str(cfg.getgems_liquidity_policy["minimum_discount"])
                    ),
                }
            )
        policies = {}
        calibration_window = None
        if calibration and calibration.observed_at <= at:
            known = datetime.fromisoformat(calibration.state["observations_cutoff"])
            try:
                artifact_key = UUID(calibration.state.get("artifact_id", ""))
            except (ValueError, TypeError):
                artifact_key = None
            measured = await s.get(FlipArtifact, artifact_key) if artifact_key else None
            if (
                measured
                and measured.version == "getgems-empirical-calibration-v1"
                and max(measured.observed_at, measured.ingested_at) <= at
            ):
                start = datetime.fromisoformat(measured.payload["window_start"])
                end = datetime.fromisoformat(measured.payload["observations_cutoff"])
                calibration_window = int((end - start).total_seconds())
            if known <= at and calibration_window and 1 <= calibration_window <= 604800:
                for collection, calibrated in calibration.state.get("collections", {}).items():
                    proposal = calibrated.get("proposal")
                    if proposal:
                        policies[collection] = DecisionPolicy(
                            calibration_id=calibration.state["calibration_id"],
                            minimum_hourly_sales=proposal["minimum_hourly_sales"],
                            minimum_comparables=proposal["minimum_comparables"],
                            minimum_discount=Decimal(str(proposal["minimum_discount"])),
                            stale_seconds=min(
                                cfg.analytics_stale_seconds, proposal["stale_seconds"]
                            ),
                            discount_cohort="COLLECTION_LEVEL",
                            comparable_window_seconds=calibration_window,
                        )
        contexts, evaluations, selection_reasons = {}, {}, {}
        for asset, item in valid_candidates.items():
            context = current_context(
                item,
                candidates[asset],
                meta.get(asset),
                offer_rows,
                valid_candidates.values(),
                at,
                cfg.analytics_stale_seconds,
            )
            contexts[asset] = context
            chosen_policy = policy or policies.get(item.collection)
            if chosen_policy is None:
                selection_reasons[asset] = ["EMPIRICAL_POLICY_NOT_CALIBRATED"]
                continue
            flow = next(
                (
                    p
                    for p in projections
                    if p["collection"] == item.collection and p["currency"] == item.currency
                ),
                {},
            )
            hourly = flow.get("windows", {}).get("1h", {})
            buyer = hourly.get("buyers", {})
            seller = hourly.get("sellers", {})
            concentration_known = (
                buyer.get("known_events", 0) > 0
                and buyer.get("unknown_events") == 0
                and seller.get("unknown_events") == 0
            )
            same_actor = any(
                e.kind == "history_sold"
                and e.collection == item.collection
                and e.buyer_key
                and e.buyer_key == e.seller_key
                and at - timedelta(hours=1) < e.event_at <= at
                for e in events
            )
            result = decide(
                item,
                events,
                at,
                chosen_policy,
                buy_side_verified=True if context["offers"]["count_observed_applicable"] else None,
                competition_checked=True
                if context["competition"]["observed_exact_cohort"]
                else None,
                fee_fields_verified=context["fees"]["status"] == "VERIFIED",
                concentration_checked=concentration_known and not same_actor,
            )
            evaluations[asset] = result
            selection_reasons[asset] = list(result.reasons)
        eligible = {
            asset
            for asset, evaluation in evaluations.items()
            if evaluation.decision in ("LIQUID_WATCH", "HOT_FLOW")
        }
        control_evidence = {asset: [str(candidates[asset].id)] for asset in valid_candidates}
        control_metadata = {
            asset: max(meta[asset].observed_at, meta[asset].ingested_at)
            for asset in valid_candidates
            if asset in meta
        }
        ordered_candidates = sorted(candidates.items())
        offset = int(previous_cycle.state.get("candidate_rotation", 0)) if previous_cycle else 0
        offset = offset % len(ordered_candidates) if ordered_candidates else 0
        rotating = ordered_candidates[offset:] + ordered_candidates[:offset]
        for asset, row in rotating[:20]:
            item = valid_candidates.get(asset)
            price, currency = (item.ask, item.currency) if item else (None, None)
            url = item.listing_url if item else None
            basis = "persisted_or_verified_native_route" if url else "exact_listing_url_unavailable"
            payload = {
                "engine": VERSION,
                "basis": "getgems_provider_liquidity",
                "source_asset_id": asset,
                "source_collection_id": row.source_collection_id,
                "market": "getgems",
                "ask": str(price) if price else None,
                "currency": currency,
                "listing_url": url,
                "listing_url_basis": basis,
                "knowledge_cutoff": at.isoformat(),
                "observed_at": row.observed_at.isoformat(),
                "ingested_at": row.ingested_at.isoformat(),
                "freshness_seconds": cfg.analytics_stale_seconds,
                "opportunity": {"decision": "SKIP"},
                "reasons": ["EMPIRICAL_POLICY_NOT_CALIBRATED"],
                "execution_confirmed": False,
                "paper_only": True,
                "controls": [],
                "control_status": "NOT_APPLICABLE",
                "coverage_complete": False,
                "decision_context_version": DECISION_CONTEXT_VERSION,
                "context": clean(contexts.get(asset, {})),
                "source_evidence_ids": [str(row.id)],
                "calibration_artifact_id": calibration.state.get("artifact_id")
                if calibration
                else None,
            }
            payload["liquidity"] = compact_metrics(
                next(
                    (
                        p
                        for p in projections
                        if p.get("collection") == row.source_collection_id
                        and p.get("currency") == currency
                    ),
                    {},
                )
            )
            if item is None:
                _, reason = candidate(
                    row,
                    meta.get(asset),
                    at,
                    cfg.analytics_stale_seconds,
                    lifecycle_by_asset.get(asset, []),
                )
                payload["reasons"] = [reason]
            elif asset in evaluations:
                result = evaluations[asset]
                payload["evaluation"] = clean(result)
                payload["comparables"] = clean(dict(result.context))
                payload["reasons"] = list(result.reasons)
                payload["liquidity_decision"] = result.decision
                payload["reference_price"] = (
                    str(result.reference) if result.reference is not None else None
                )
                payload["evidence_ids"] = list(result.evidence_ids)
                if result.decision in ("LIQUID_WATCH", "HOT_FLOW"):
                    matched = freeze_controls(
                        item,
                        valid_candidates.values(),
                        at,
                        excluded_assets=eligible,
                        maximum=3,
                        stale_seconds=cfg.analytics_stale_seconds,
                        evidence_by_asset=control_evidence,
                        metadata_known_at=control_metadata,
                        selection_reasons=selection_reasons,
                    )
                    if item.listing_url:
                        payload["opportunity"] = {
                            "decision": "STRONG_WATCH" if result.decision == "HOT_FLOW" else "WATCH"
                        }
                        payload["controls"] = matched
                        payload["control_status"] = "MATCHED" if matched else "UNAVAILABLE"
                        payload["reasons"] = [
                            *payload["reasons"],
                            "CONTROL_MATCHED" if matched else "CONTROL_UNAVAILABLE",
                        ]
                        watch += 1
                    else:
                        payload["reasons"] = ["EXACT_LISTING_URL_UNAVAILABLE"]
                        payload["liquidity_decision"] = "SKIP"
            key = uuid5(
                NAMESPACE_URL,
                f"{VERSION}:{DECISION_CONTEXT_VERSION}:decision:"
                f"{row.id}:{int(at.timestamp()) // 300}",
            )
            payload["id"] = str(key)
            await append_artifact(
                s, key=key, kind="decision", version=VERSION, payload=clean(payload), observed_at=at
            )
            decisions.append(str(key))
            decision_payloads.append(payload)
        stage_counts = Counter(
            stage
            for result in evaluations.values()
            for stage, outcome in result.funnel
            if outcome == "PASS"
        )
        tiers = Counter(dict(result.context).get("tier") for result in evaluations.values())
        signal_funnel = {
            "total_evaluated": len(candidates),
            "fresh": len(valid_candidates),
            "policy_evaluated": len(evaluations),
            "liquid_collection": stage_counts["COLLECTION_LIQUIDITY"],
            **{f"comparable_tier_{tier}": tiers[tier] for tier in ("A", "B", "C", "D", "E")},
            "passed_trend": stage_counts["PRICE_TREND"],
            "passed_competition": stage_counts["ACTIVE_COMPETITION"],
            "passed_economics": stage_counts["PRICE_DISCOUNT"],
            "eligible_before_output_cap": len(eligible),
            "persisted_watch": watch,
            "basis": "BOUNDED_ROTATING_PARTIAL_NOT_FULL_MARKET",
            "stages_are_sequential": True,
        }
        state = clean(
            {
                "engine": VERSION,
                "status": "SHADOW_RUNNING",
                "cutoff": at.isoformat(),
                "provider_collection_currency_groups": len(projections),
                "sales_rows": len(sold),
                "projections": compact_metrics(projections),
                "decisions": len(decisions),
                "candidate_rotation": offset + len(decisions),
                "watch": watch,
                "candidate_rejections": rejection_reasons,
                "capped": capped or meta_capped or quote_capped or cancel_capped or offers_capped,
                "policy_status": "CONFIGURED"
                if policy
                else "EMPIRICAL_PROPOSALS_SHADOW"
                if policies
                else "NOT_CALIBRATED",
                "native_calibrated_collections": len(policies),
                "eligible_before_control_matching": len(eligible),
                "signal_funnel": signal_funnel,
                "research_coverage": research_coverage(decision_payloads),
                "controls_pending": bool(
                    watch or previous_cycle and previous_cycle.state.get("controls_pending")
                ),
                "economic_status": "EDGE_NOT_YET_TESTED",
                "paper_only": True,
            }
        )
        await save_market_checkpoint(s, "getgems", "liquidity", state, utcnow())
        await append_artifact(
            s,
            key=uuid5(NAMESPACE_URL, f"{VERSION}:cycle:{at.isoformat()}"),
            kind="cycle",
            version=VERSION,
            payload=state,
            observed_at=at,
        )
    return state


async def maybe_calibrate(sessions, cfg):
    from app.getgems_flow.research import research_snapshot, save_research

    at = utcnow()
    async with sessions() as s:
        saved = await s.get(MarketplaceCheckpoint, ("getgems", "calibration"))
        backfill = await s.get(MarketplaceCheckpoint, ("getgems", "history:calibration_sold_24h"))
    complete = bool(backfill and backfill.state.get("provider_window_exhausted"))
    if (
        saved
        and (at - saved.observed_at).total_seconds() < 3600
        and (not complete or saved.state.get("closed_sold_backfill_complete"))
    ):
        return
    research = await research_snapshot(sessions, cfg)
    await save_research(sessions, research)
    async with sessions.begin() as s:
        projection = await s.get(MarketplaceCheckpoint, ("getgems", "calibration"))
        await save_market_checkpoint(
            s,
            "getgems",
            "calibration",
            {**projection.state, "closed_sold_backfill_complete": complete},
            utcnow(),
        )


async def control_outcomes(sessions, at):
    # Repeat audits are needed: a provider can publish a sale after its event hour.
    # Each member/horizon outcome is content-versioned; old censored facts stay intact.
    async with sessions.begin() as s:
        await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
        recently_polled = (
            select(MarketplaceCheckpoint.scope)
            .where(
                MarketplaceCheckpoint.source == "getgems",
                MarketplaceCheckpoint.scope == func.concat("control-followup:", FlipArtifact.id),
                MarketplaceCheckpoint.observed_at >= at - timedelta(hours=1),
                MarketplaceCheckpoint.observed_at <= at,
            )
            .correlate(FlipArtifact)
            .exists()
        )
        rows = (
            await s.scalars(
                select(FlipArtifact)
                .where(
                    FlipArtifact.kind == "decision",
                    FlipArtifact.version == VERSION,
                    FlipArtifact.payload["decision_context_version"]
                    .as_string()
                    .in_(["getgems-context-controls-v2", DECISION_CONTEXT_VERSION]),
                    FlipArtifact.payload["opportunity"]["decision"]
                    .as_string()
                    .in_(["WATCH", "STRONG_WATCH"]),
                    FlipArtifact.observed_at >= at - timedelta(days=8),
                    FlipArtifact.observed_at <= at - timedelta(hours=1),
                    FlipArtifact.ingested_at <= at,
                    ~recently_polled,
                )
                .order_by(FlipArtifact.observed_at, FlipArtifact.id)
                .limit(4)
            )
        ).all()
        added = 0
        for row in rows:
            added += await append_control_outcomes(s, row, at)
            await save_market_checkpoint(
                s,
                "getgems",
                "control-followup:" + str(row.id),
                {"evaluated_at": at.isoformat()},
                utcnow(),
            )
        return added


async def run_worker(engine, sessions, cfg):
    if not (
        cfg.getgems_liquidity_enabled or getattr(cfg, "getgems_liquidity_shadow_enabled", False)
    ):
        return
    while True:
        try:
            async with engine.connect() as guard:
                locked = await guard.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK})
                await guard.commit()
                if locked:
                    try:
                        try:
                            await maybe_calibrate(sessions, cfg)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            async with sessions.begin() as s:
                                await save_market_checkpoint(
                                    s,
                                    "getgems",
                                    "calibration_health",
                                    {
                                        "status": "READ_UNAVAILABLE",
                                        "error_type": type(exc).__name__,
                                    },
                                    utcnow(),
                                )
                        state = await cycle(sessions, cfg)
                        if state.get("controls_pending"):
                            await control_outcomes(sessions, utcnow())
                    finally:
                        await guard.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK})
                        await guard.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            async with sessions.begin() as s:
                await save_market_checkpoint(
                    s,
                    "getgems",
                    "liquidity_health",
                    {"status": "READ_UNAVAILABLE", "error_type": type(exc).__name__},
                    utcnow(),
                )
        await asyncio.sleep(cfg.getgems_liquidity_interval_seconds)


def router(sessions):
    routes = APIRouter(prefix="/getgems/liquidity", tags=["Getgems provider liquidity"])

    @routes.get("/status")
    async def status():
        async with sessions() as s:
            row = await s.get(MarketplaceCheckpoint, ("getgems", "liquidity"))
            health = await s.get(MarketplaceCheckpoint, ("getgems", "liquidity_health"))
            state = dict(row.state) if row else {"status": "NOT_STARTED", "paper_only": True}
            state["last_success_at"] = row.observed_at.isoformat() if row else None
            state["age_seconds"] = (utcnow() - row.observed_at).total_seconds() if row else None
            history = await s.get(MarketplaceCheckpoint, ("getgems", "history:global_durable"))
            state["history"] = (
                {
                    k: history.state.get(k)
                    for k in ("watermark", "completed_through", "last_success_at", "blocked_reason")
                }
                if history
                else None
            )
            enrichment = await s.get(MarketplaceCheckpoint, ("getgems", "liquidity_enrichment"))
            state["registry_epoch"] = enrichment.state.get("registry_epoch") if enrichment else None
            latest_offers = await s.scalar(
                select(MarketplaceEvidence.observed_at)
                .where(
                    MarketplaceEvidence.source == "getgems",
                    MarketplaceEvidence.kind == "offer_quote",
                )
                .order_by(MarketplaceEvidence.observed_at.desc())
                .limit(1)
            )
            state["offers_observed_at"] = latest_offers
            if health and (not row or health.observed_at > row.observed_at):
                state["latest_health"] = health.state
                state["status"] = "DEGRADED"
            return state

    @routes.get("/collections")
    async def collections(as_of: datetime | None = None):
        cutoff = as_of or utcnow()
        if cutoff.tzinfo is None or cutoff > utcnow():
            raise HTTPException(422, "invalid_as_of")
        async with sessions.begin() as s:
            await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
            row = await s.scalar(
                select(FlipArtifact)
                .where(
                    FlipArtifact.kind == "cycle",
                    FlipArtifact.version == VERSION,
                    FlipArtifact.observed_at >= cutoff - timedelta(days=1),
                    FlipArtifact.observed_at <= cutoff,
                    FlipArtifact.ingested_at <= cutoff,
                )
                .order_by(FlipArtifact.observed_at.desc())
                .limit(1)
            )
            return row.payload if row else {"status": "UNKNOWN", "as_of": cutoff.isoformat()}

    @routes.get("/calibration")
    async def calibration_read(as_of: datetime | None = None):
        from app.getgems_flow.research import stored_research

        try:
            return await stored_research(sessions, as_of)
        except ValueError:
            raise HTTPException(422, "invalid_as_of") from None

    @routes.get("/controls")
    async def controls_read(as_of: datetime | None = None):
        at = as_of or utcnow()
        if at.tzinfo is None or at > utcnow():
            raise HTTPException(422, "invalid_as_of")
        async with sessions.begin() as s:
            await s.execute(text("SET LOCAL statement_timeout='5000ms'"))
            current = await s.get(MarketplaceCheckpoint, ("getgems", "liquidity"))
            control_coverage = (
                current.state.get("research_coverage", {})
                if current and current.observed_at <= at
                else {"status": "UNKNOWN_AS_OF"}
            )
            if not current or not current.state.get("controls_pending"):
                return {
                    **compare_outcomes(()),
                    "as_of": at.isoformat(),
                    "capped": False,
                    "status": "INSUFFICIENT_HISTORY",
                    "signal_research_coverage": control_coverage,
                }
            rows = (
                await s.scalars(
                    select(FlipArtifact)
                    .where(
                        FlipArtifact.kind == "outcome",
                        FlipArtifact.version == CONTROLS_VERSION,
                        FlipArtifact.observed_at >= at - timedelta(days=8),
                        FlipArtifact.observed_at <= at,
                        FlipArtifact.ingested_at <= at,
                    )
                    .order_by(FlipArtifact.observed_at.desc())
                    .limit(1001)
                )
            ).all()
            result = compare_outcomes(row.payload for row in rows[:1000])
            result["signal_research_coverage"] = control_coverage
            result.update(
                as_of=at.isoformat(),
                capped=len(rows) > 1000,
                status="OBSERVED_MATCHED_RESEARCH" if rows else "INSUFFICIENT_HISTORY",
            )
            return result

    return routes
