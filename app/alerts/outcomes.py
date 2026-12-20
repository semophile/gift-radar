"""Bounded DB-only forward observations; absence of evidence is never a sale label."""

import hashlib
import json
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from app.alerts.policy import number
from app.models import ListingSnapshot, MarketplaceEvidence, OfficialSaleEvidence, OwnerObservation


async def observe(session, snapshot, sent_at, at):
    if snapshot.get("basis") == "getgems_provider_liquidity":
        return await observe_native(session, snapshot, sent_at, at)
    gift, listing = UUID(snapshot["gift_id"]), UUID(snapshot["listing_id"])
    quote = await session.scalar(
        select(ListingSnapshot)
        .where(
            ListingSnapshot.listing_id == listing,
            ListingSnapshot.observed_at > sent_at,
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
        )
        .order_by(ListingSnapshot.observed_at.desc(), ListingSnapshot.ingested_at.desc())
        .limit(1)
    )
    # Reuse the freshness policy captured in the original upstream decision.
    max_age = snapshot.get("freshness_seconds")
    fresh = (
        quote is not None
        and isinstance(max_age, (int, float))
        and (at - quote.observed_at).total_seconds() <= max_age
    )
    result = {
        "as_of": at.isoformat(),
        "alert_sent_at": sent_at.isoformat(),
        "listing_status": "CENSORED_UNKNOWN",
        "ask_before": snapshot.get("ask"),
        "ask_after": None,
        "currency": snapshot.get("currency"),
        "provider_sold": False,
        "official_sale_report": False,
        "owner_changed": False,
        "transfer": False,
        "execution": False,
        "execution_price": None,
        "execution_currency": None,
        "evidence": [],
        "partial": True,
        "comparable_market_movement": "unavailable",
    }
    if quote:
        result["snapshot_id"] = str(quote.id)
        result["quote_observed_at"] = quote.observed_at.isoformat()
        result["quote_ingested_at"] = quote.ingested_at.isoformat()
        if quote.status == "missing_unconfirmed":
            result["listing_status"] = "missing_unconfirmed"
        elif fresh and quote.status == "listed":
            result["listing_status"] = "still_listed"
            if quote.currency == result["currency"] and quote.price is not None:
                result["ask_after"] = str(quote.price)
                if number(result["ask_after"]) != number(result["ask_before"]):
                    result["listing_status"] = "ask_changed"
    owner = await session.scalar(
        select(OwnerObservation)
        .where(
            OwnerObservation.gift_id == gift,
            OwnerObservation.observed_at > sent_at,
            OwnerObservation.observed_at <= at,
            OwnerObservation.ingested_at <= at,
            OwnerObservation.owner_changed.is_(True),
        )
        .order_by(OwnerObservation.observed_at.desc())
        .limit(1)
    )
    if owner:
        result["owner_changed"] = True
        result["evidence"].append({"id": str(owner.id), "type": "owner_change_not_sale"})
    evidence = (
        await session.scalars(
            select(MarketplaceEvidence)
            .where(
                MarketplaceEvidence.gift_id == gift,
                MarketplaceEvidence.observed_at <= at,
                MarketplaceEvidence.ingested_at <= at,
                MarketplaceEvidence.event_at > sent_at,
                MarketplaceEvidence.event_at <= at,
                MarketplaceEvidence.kind.in_(("history_sold", "verification")),
            )
            .order_by(MarketplaceEvidence.event_at.desc())
            .limit(50)
        )
    ).all()
    for row in evidence:
        p = row.payload
        if row.source == "getgems" and row.kind == "history_sold":
            result["provider_sold"] = True
            result["evidence"].append({"id": str(row.id), "type": "provider_SOLD_unverified"})
        elif row.source == "tonapi" and row.kind == "verification":
            if p.get("verification_status") in ("NFT_TRANSFER_VERIFIED", "EXECUTION_VERIFIED"):
                result["transfer"] = True
                result["evidence"].append({"id": str(row.id), "type": p["verification_status"]})
            # Consume the existing verifier verdict, never derive one from transfers/SOLD.
            if (
                p.get("verification_status") == "EXECUTION_VERIFIED"
                and p.get("execution_confirmed") is True
            ):
                result["execution"] = True
                amount = number(p.get("execution_amount"))
                if (
                    p.get("execution_price_verified") is True
                    and amount is not None
                    and amount > 0
                    and p.get("execution_currency") in ("TON", "XTR")
                ):
                    if result["execution_price"] is None:
                        result["execution_price"] = str(amount)
                        result["execution_currency"] = p["execution_currency"]
    sale = await session.scalar(
        select(OfficialSaleEvidence)
        .where(
            OfficialSaleEvidence.gift_id == gift,
            OfficialSaleEvidence.event_at > sent_at,
            OfficialSaleEvidence.event_at <= at,
            OfficialSaleEvidence.observed_at <= at,
            OfficialSaleEvidence.ingested_at <= at,
        )
        .order_by(OfficialSaleEvidence.event_at.desc())
        .limit(1)
    )
    if sale:
        result["official_sale_report"] = True
        result["evidence"].append(
            {"id": str(sale.id), "type": "official_provider_last_sale_report"}
        )
    if result["listing_status"] == "CENSORED_UNKNOWN":
        result["observation_status"] = "CENSORED_UNKNOWN"
    else:
        result["observation_status"] = "PARTIAL_OBSERVATION"
    before, after = number(result["ask_before"]), number(result["ask_after"])
    result["ask_change_fraction"] = (
        str((after - before) / before) if before and after is not None else None
    )
    return result


def semantic_key(outcome):
    keys = (
        "listing_status",
        "ask_after",
        "currency",
        "provider_sold",
        "official_sale_report",
        "owner_changed",
        "transfer",
        "execution",
        "execution_price",
        "execution_currency",
    )
    return hashlib.sha256(
        json.dumps({k: outcome.get(k) for k in keys}, sort_keys=True).encode()
    ).hexdigest()


def checkpoints(sent_at, at, completed, horizons):
    return [h for h in horizons if h not in completed and sent_at + timedelta(seconds=h) <= at]


async def observe_native(session, snapshot, sent_at, at):
    start = max(sent_at, datetime.fromisoformat(snapshot["knowledge_cutoff"]))
    rows = (
        await session.scalars(
            select(MarketplaceEvidence)
            .where(
                MarketplaceEvidence.source == "getgems",
                MarketplaceEvidence.source_asset_id == snapshot["source_asset_id"],
                MarketplaceEvidence.source_collection_id == snapshot["source_collection_id"],
                MarketplaceEvidence.event_at > start,
                MarketplaceEvidence.event_at <= at,
                MarketplaceEvidence.observed_at > start,
                MarketplaceEvidence.observed_at <= at,
                MarketplaceEvidence.ingested_at > start,
                MarketplaceEvidence.ingested_at <= at,
                MarketplaceEvidence.kind.in_(
                    ("history_sold", "history_cancelSale", "history_putUpForSale")
                ),
            )
            .order_by(MarketplaceEvidence.event_at.desc(), MarketplaceEvidence.ingested_at.desc())
            .limit(50)
        )
    ).all()
    return native_outcome(snapshot, rows, sent_at, at)


def native_outcome(snapshot, rows, sent_at, at):
    result = {
        "as_of": at.isoformat(),
        "alert_sent_at": sent_at.isoformat(),
        "listing_status": "CENSORED_UNKNOWN",
        "observation_status": "CENSORED_UNKNOWN",
        "ask_before": snapshot.get("ask"),
        "ask_after": None,
        "currency": snapshot.get("currency"),
        "provider_sold": False,
        "execution": False,
        "execution_price": None,
        "execution_currency": None,
        "official_sale_report": False,
        "owner_changed": False,
        "transfer": False,
        "evidence": [],
        "partial": True,
        "ask_change_fraction": None,
        "comparable_market_movement": "unavailable",
        "basis": "getgems_provider_liquidity",
        "source_asset_id": snapshot["source_asset_id"],
    }
    cutoff = max(sent_at, datetime.fromisoformat(snapshot["knowledge_cutoff"]))
    valid = [
        r
        for r in rows
        if (
            r.source == "getgems"
            and r.source_asset_id == snapshot["source_asset_id"]
            and r.source_collection_id == snapshot["source_collection_id"]
            and r.event_at is not None
            and cutoff < r.event_at <= r.observed_at <= r.ingested_at <= at
        )
    ]
    if not valid:
        return result
    row = max(valid, key=lambda r: (r.event_at, r.ingested_at))
    kind = row.kind
    result["evidence"] = [{"id": str(row.id), "type": kind + "_provider_only"}]
    result["observation_status"] = "PARTIAL_OBSERVATION"
    if kind == "history_sold":
        result.update(provider_sold=True, listing_status="provider_sold_unverified")
    elif kind == "history_cancelSale":
        result["listing_status"] = "provider_cancelled"
    elif kind == "history_putUpForSale":
        from app.getgems_flow.metrics import amount

        currency, price, _ = amount(row.payload.get("data", {}).get("typeData", {}))
        result["listing_status"] = "provider_listed"
        if currency == snapshot.get("currency") and price is not None:
            result["ask_after"] = str(price)
            before = number(snapshot.get("ask"))
            if before and before != price:
                result["listing_status"] = "provider_repriced"
                result["ask_change_fraction"] = str((price - before) / before)
    return result
