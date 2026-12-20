"""Independent shadow receipts in existing append-only marketplace_evidence.

High-level actions discover supporting facts only. A successful NFT transaction
and contract-linked TON flow must converge; unknown settlement price stays None.
No consumer of production sale labels reads this module or source.
"""

import asyncio
import hashlib
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import String, case, cast, literal, or_, select, text

from app.adapters.tonapi import HASH, TonapiClient, address, digest
from app.domain import utcnow
from app.identity.engine import CONFIRMED
from app.identity.models import IdentityEvidence
from app.models import Listing, ListingSnapshot, MarketplaceCheckpoint, MarketplaceEvidence
from app.repository import persist_market_evidence, save_market_checkpoint

VERSION = "tonapi-shadow-evidence-v1"
LOCK = 719306015
RETRYABLE = frozenset(
    {
        "TONAPI_TIMEOUT",
        "TONAPI_SERVER_ERROR",
        "TONAPI_CONNECTION_FAILURE",
        "TONAPI_RATE_LIMITED",
        "TONAPI_COOLDOWN",
        "TONAPI_BUDGET_EXHAUSTED",
    }
)


def addr(value):
    return address(value.get("address") if isinstance(value, dict) else value)


def transactions(trace: dict) -> list[dict]:
    pending = [trace]
    result: list[dict] = []
    while pending:
        node = pending.pop()
        if len(result) >= 128 or not isinstance(node, dict) or node.get("emulated") is True:
            raise ValueError("trace_untrusted_or_capacity")
        tx = node.get("transaction")
        children = node.get("children", [])
        if not isinstance(tx, dict) or not isinstance(children, list):
            raise ValueError("trace_contract_mismatch")
        result.append(tx)
        pending.extend(children)
    hashes = [tx.get("hash") for tx in result]
    if any(not isinstance(h, str) or not HASH.fullmatch(h) for h in hashes):
        raise ValueError("trace_transaction_identity_missing")
    if len(set(hashes)) != len(hashes):
        raise ValueError("trace_duplicate_transaction")
    return result


def successful(tx):
    return tx.get("success") is True and tx.get("aborted") is False


def classify(
    candidate: dict,
    nft: dict,
    trace: dict,
    event: dict | None,
    known_at: datetime,
    contract: dict | None = None,
) -> dict:
    """Bounded normalized proof. Current NFT owner is never historical owner proof."""
    result = {
        "schema_version": VERSION,
        "verifier_version": VERSION,
        "candidate_id": candidate["id"],
        "marketplace": "getgems",
        "provider_status": "SOLD",
        "provider_observed_at": candidate["observed_at"],
        "canonical_gift_id": candidate.get("gift_id"),
        "identity_known_at": candidate.get("identity_known_at"),
        "nft_address": address(candidate.get("nft_address")),
        "collection_address": address(candidate.get("collection_address")),
        "event_occurred_at": candidate["event_at"],
        "evidence_known_at": known_at.isoformat(),
        "ingested_at": known_at.isoformat(),
        "verification_status": "NO_MATCH",
        "verification_reason": "transfer_not_proven",
        "nft_transfer_observed": None,
        "value_transfer_observed": None,
        "purchase_action_observed": None,
        "execution_price_verified": False,
        "execution_amount": None,
        "execution_currency": None,
        "learning_sale_label_eligible": False,
        "execution_confirmed": False,
        "mode": "shadow",
        "network": candidate.get("network", "mainnet"),
        "raw_payload_digest": digest({"nft": nft, "trace": trace, "event": event}),
    }

    def state(status, reason):
        result.update(verification_status=status, verification_reason=reason)
        return result

    if not candidate.get("gift_id") or not candidate.get("identity_known_at"):
        return state("TONAPI_UNAVAILABLE", "canonical_identity_not_confirmed")
    if datetime.fromisoformat(candidate["identity_known_at"]) > known_at:
        return state("TONAPI_UNAVAILABLE", "identity_not_known_at_verification")
    if (
        not addr(nft.get("address"))
        or not addr(nft.get("collection"))
        or type(nft.get("verified")) is not bool
    ):
        return state("TONAPI_UNAVAILABLE", "TONAPI_NFT_CONTRACT_MISMATCH")
    if (
        addr(nft.get("address")) != result["nft_address"]
        or addr(nft.get("collection")) != result["collection_address"]
    ):
        return state("CONTRADICTED", "nft_or_collection_mismatch")
    if nft.get("verified") is not True:
        return state("TONAPI_UNAVAILABLE", "nft_collection_membership_unverified")
    txs = transactions(trace)
    if candidate.get("transaction_hash", "").lower() not in {tx["hash"].lower() for tx in txs}:
        return state("NO_MATCH", "provider_transaction_not_in_trace")
    transfers = []
    for tx in txs:
        message = tx.get("in_msg") or {}
        if not isinstance(message, dict):
            raise ValueError("trace_message_contract_mismatch")
        body = message.get("decoded_body") or {}
        if (
            addr(tx.get("account")) == result["nft_address"]
            and successful(tx)
            and message.get("op_code") == "0x5fcc3d14"
            and message.get("bounced") is False
            and isinstance(body, dict)
            and addr(body.get("new_owner"))
        ):
            occurred = datetime.fromtimestamp(tx["utime"], UTC)
            event_at = datetime.fromisoformat(candidate["event_at"])
            if occurred <= known_at and abs((occurred - event_at).total_seconds()) <= 300:
                transfers.append((tx, message, addr(body["new_owner"])))
    if len(transfers) > 1:
        return state("AMBIGUOUS", "multiple_compatible_nft_transfers")
    if not transfers:
        return state("NO_MATCH", "successful_temporally_matching_transfer_missing")
    tx, message, buyer = transfers[0]
    if (
        not tx.get("raw")
        or not tx.get("state_update_old")
        or not tx.get("state_update_new")
        or tx["state_update_old"] == tx["state_update_new"]
    ):
        return state("CANDIDATE_MATCH", "raw_state_transition_missing")
    sale = addr(message.get("source"))
    result.update(
        nft_transfer_observed=True,
        tonapi_transaction_hash=tx["hash"],
        tonapi_trace_id=txs[0]["hash"],
        buyer_address=buyer,
        seller_address=None,
        transfer_sender=sale,
        event_occurred_at=datetime.fromtimestamp(tx["utime"], UTC).isoformat(),
        transaction_hashes=[t["hash"] for t in txs],
        transaction_raw_digests=[
            hashlib.sha256(str(t.get("raw", "")).encode()).hexdigest() for t in txs
        ],
        logical_execution_id=str(
            uuid5(
                NAMESPACE_URL,
                f"tonapi:{result['network']}:{result['nft_address']}:{tx['hash'].lower()}",
            )
        ),
    )
    # A pre-event Getgems contract observation binds the settlement to this NFT.
    # It is supporting provider evidence, not a general allowlist of arbitrary wallets.
    if (
        not contract
        or address(contract.get("address")) != sale
        or contract.get("contract_type") != "sale-contract"
    ):
        return state("NFT_TRANSFER_VERIFIED", "sale_contract_binding_missing")
    if (
        address(contract.get("nft_address")) != result["nft_address"]
        or datetime.fromisoformat(contract["observed_at"])
        > datetime.fromisoformat(candidate["event_at"])
        or datetime.fromisoformat(contract["known_at"]) > known_at
    ):
        return state("CONTRADICTED", "sale_contract_binding_conflict")
    seller = address(contract.get("seller"))
    if contract.get("buyer") and address(contract["buyer"]) != buyer:
        return state("CONTRADICTED", "action_buyer_disagrees_with_nft_transfer")
    if not seller or seller == buyer or sale in (seller, buyer):
        return state("NFT_TRANSFER_VERIFIED", "historical_seller_unknown")
    sale_txs = [t for t in txs if addr(t.get("account")) == sale and successful(t)]
    linked = [
        t
        for t in sale_txs
        if any(
            out.get("hash") == message.get("hash") and message.get("hash")
            for out in t.get("out_msgs", [])
            if isinstance(out, dict)
        )
    ]
    if not linked or any(not t.get("raw") for t in linked):
        return state("NFT_TRANSFER_VERIFIED", "sale_to_nft_transaction_link_missing")
    incoming, payouts = [], []
    for sale_tx in linked:
        msg = sale_tx.get("in_msg") or {}
        outs = sale_tx.get("out_msgs", [])
        if (
            addr(msg.get("source")) == buyer
            and addr(msg.get("destination")) == sale
            and type(msg.get("value")) is int
            and msg["value"] > 0
            and msg.get("bounced") is False
        ):
            incoming.append(msg["value"])
        for out in outs:
            if (
                addr(out.get("source")) == sale
                and addr(out.get("destination")) == seller
                and type(out.get("value")) is int
                and out["value"] > 0
                and out.get("bounced") is False
            ):
                # Require that emitted settlement reached a successful receiving transaction.
                if any(
                    successful(t)
                    and addr(t.get("account")) == seller
                    and (t.get("in_msg") or {}).get("hash") == out.get("hash")
                    and out.get("hash")
                    for t in txs
                ):
                    payouts.append(out["value"])
    if len(incoming) != 1 or not payouts:
        return state("NFT_TRANSFER_VERIFIED", "buyer_payment_and_seller_receipt_not_converged")
    if sum(payouts) > incoming[0]:
        return state("CONTRADICTED", "settlement_value_incompatible")
    result.update(
        value_transfer_observed=True,
        seller_address=seller,
        buyer_payment_nano=str(incoming[0]),
        seller_receipts_nano=str(sum(payouts)),
        contract_evidence_id=contract.get("evidence_id"),
    )
    if isinstance(event, dict):
        result["purchase_action_observed"] = any(
            isinstance(a, dict) and a.get("type") == "NftPurchase"
            for a in event.get("actions", [])
            if isinstance(event.get("actions", []), list)
        )
    # Value attached to a message includes gas/excesses; it is NOT the sale price.
    return state(
        "EXECUTION_VERIFIED",
        "provider_candidate_nft_transfer_contract_and_value_flow_converged_price_unknown",
    )


async def verify(client: TonapiClient, candidate: dict, contract: dict | None = None) -> dict:
    proofs = {}
    for name, path in (
        ("nft", "/v2/nfts/" + candidate["nft_address"]),
        ("trace", "/v2/traces/" + candidate["transaction_hash"]),
    ):
        response = await client.read(path)
        if response["status"] != "OK":
            return {
                "verification_status": "TONAPI_UNAVAILABLE",
                "verification_reason": response["status"],
                "learning_sale_label_eligible": False,
                "execution_price_verified": False,
                "execution_amount": None,
                "mode": "shadow",
                "candidate_id": candidate["id"],
                "schema_version": VERSION,
            }
        proofs[name] = response["payload"]
    # Optional interpreted actions supply counterparties only; raw linked facts
    # must independently prove movement/payment and a prior Getgems contract binds the NFT.
    event = None
    if contract:
        action_response = await client.read("/v2/events/" + candidate["transaction_hash"])
        if action_response["status"] == "OK":
            event = action_response["payload"]
            actions = event.get("actions", [])
            matches = (
                [
                    a.get("NftPurchase", {})
                    for a in actions
                    if isinstance(a, dict)
                    and a.get("type") == "NftPurchase"
                    and a.get("status") == "ok"
                    and isinstance(a.get("NftPurchase"), dict)
                    and addr(a["NftPurchase"].get("nft")) == candidate["nft_address"]
                ]
                if isinstance(actions, list)
                else []
            )
            if len(matches) == 1:
                contract = {
                    **contract,
                    "seller": addr(matches[0].get("seller")),
                    "buyer": addr(matches[0].get("buyer")),
                }
    try:
        return classify(candidate, proofs["nft"], proofs["trace"], event, utcnow(), contract)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return {
            "verification_status": "TONAPI_UNAVAILABLE",
            "verification_reason": "TONAPI_PARSER_MISMATCH",
            "learning_sale_label_eligible": False,
            "execution_price_verified": False,
            "execution_amount": None,
            "candidate_id": candidate["id"],
            "schema_version": VERSION,
        }


async def select_candidates(session, cfg, at, cursor=None):
    # A high-water cursor would permanently skip a later-resolved identity.
    # Per-candidate due checkpoints preserve bounded, resumable reconsideration.
    marker = MarketplaceCheckpoint
    identity_ready = (
        select(IdentityEvidence.id)
        .where(
            IdentityEvidence.source == "getgems",
            IdentityEvidence.source_gift_id == MarketplaceEvidence.source_asset_id,
            IdentityEvidence.status == CONFIRMED,
            IdentityEvidence.observed_at <= at,
            IdentityEvidence.ingested_at <= at,
        )
        .exists()
    )
    statement = select(MarketplaceEvidence).where(
        MarketplaceEvidence.source == "getgems",
        MarketplaceEvidence.kind == "history_sold",
        MarketplaceEvidence.event_at >= at - timedelta(days=cfg.tonapi_lookback_days),
        MarketplaceEvidence.observed_at <= at,
        MarketplaceEvidence.ingested_at <= at,
    )
    statement = statement.outerjoin(
        marker,
        (marker.source == "tonapi")
        & (marker.scope == literal("candidate:") + cast(MarketplaceEvidence.id, String)),
    )
    statement = statement.where(
        or_(marker.scope.is_(None), marker.state["next_due_at"].as_string() <= at.isoformat())
    )
    return (
        await session.scalars(
            statement.order_by(
                case((identity_ready, 0), else_=1),
                MarketplaceEvidence.event_at.desc(),
                MarketplaceEvidence.id,
            ).limit(cfg.tonapi_max_candidates)
        )
    ).all()


async def candidate_identity(session, row, at):
    proof = await session.scalar(
        select(IdentityEvidence)
        .where(
            IdentityEvidence.source == "getgems",
            IdentityEvidence.source_gift_id == row.source_asset_id,
            IdentityEvidence.observed_at <= at,
            IdentityEvidence.ingested_at <= at,
        )
        .order_by(IdentityEvidence.observed_at.desc(), IdentityEvidence.ingested_at.desc())
        .limit(1)
    )
    if not proof or proof.status != CONFIRMED or not proof.canonical_gift_id:
        return None
    if row.gift_id and row.gift_id != proof.canonical_gift_id:
        return None
    return proof


async def prior_contract(session, row, at):
    """Existing immutable listing evidence only, never current owner state."""
    previous = await session.scalar(
        select(ListingSnapshot)
        .join(Listing, Listing.id == ListingSnapshot.listing_id)
        .where(
            Listing.source == "getgems",
            Listing.gift_id == row.gift_id,
            ListingSnapshot.observed_at <= row.event_at,
            ListingSnapshot.ingested_at <= at,
            ListingSnapshot.provenance["sale_contract_type"].as_string() == "sale-contract",
        )
        .order_by(ListingSnapshot.observed_at.desc(), ListingSnapshot.ingested_at.desc())
        .limit(1)
    )
    if not previous:
        return None
    contract_address = address(previous.provenance.get("sale_contract_address"))
    if not contract_address:
        return None
    return {
        "address": contract_address,
        "contract_type": "sale-contract",
        "nft_address": address(row.source_asset_id),
        "observed_at": previous.observed_at.isoformat(),
        "known_at": previous.ingested_at.isoformat(),
        "evidence_id": str(previous.id),
    }


async def cycle(sessions, cfg, client):
    async with sessions() as session:
        checkpoint = await session.get(MarketplaceCheckpoint, ("tonapi", "worker"))
        state: dict[str, Any] = (
            dict(checkpoint.state) if checkpoint else {"checked_candidates": 0, "cursor": None}
        )
    if not cfg.tonapi_api_key or not cfg.tonapi_api_key.get_secret_value():
        state["status"] = "TONAPI_NOT_CONFIGURED"
    else:
        state["status"] = "SHADOW_RUNNING"
        async with sessions() as session:
            rate = await session.get(MarketplaceCheckpoint, ("tonapi", "rate"))
            used = sum(
                t > utcnow().timestamp() - 3600
                for t in (rate.state.get("reservations", []) if rate else [])
            )
            if used >= cfg.tonapi_hourly_request_budget:
                state["status"] = "TONAPI_BUDGET_EXHAUSTED"

        # Hourly reservations are persisted BEFORE each invocation, including retries.
        async def reserve():
            now = utcnow()
            async with sessions.begin() as session:
                rate = await session.get(MarketplaceCheckpoint, ("tonapi", "rate"))
                stamps = [
                    t
                    for t in (rate.state.get("reservations", []) if rate else [])
                    if t > now.timestamp() - 3600
                ]
                if len(stamps) >= cfg.tonapi_hourly_request_budget:
                    state["status"] = "TONAPI_BUDGET_EXHAUSTED"
                    return False
                stamps.append(now.timestamp())
                await save_market_checkpoint(
                    session,
                    "tonapi",
                    "rate",
                    {"reservations": stamps, "cooldown_until": client.cooldown_until},
                    now,
                )
                state["budget_used"] = len(stamps)
            return True

        client.reserve = reserve
        async with sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='5000'"))
            rows = await select_candidates(session, cfg, utcnow(), state.get("cursor"))
        for row in rows:
            data = row.payload.get("data", {})
            asset, collection, tx_hash = (
                address(row.source_asset_id),
                address(row.source_collection_id),
                data.get("hash"),
            )
            async with sessions() as session:
                identity = await candidate_identity(session, row, utcnow())
                contract = await prior_contract(session, row, utcnow()) if row.gift_id else None
                prior_attempt = await session.get(
                    MarketplaceCheckpoint, ("tonapi", "candidate:" + str(row.id))
                )
                attempts = prior_attempt.state.get("attempts", 0) if prior_attempt else 0
            candidate = {
                "id": str(row.id),
                "nft_address": asset,
                "collection_address": collection,
                "transaction_hash": tx_hash,
                "observed_at": row.observed_at.isoformat(),
                "event_at": row.event_at.isoformat(),
                "network": cfg.tonapi_network,
                "gift_id": str(identity.canonical_gift_id) if identity else None,
                "identity_known_at": max(identity.observed_at, identity.ingested_at).isoformat()
                if identity
                else None,
            }
            code = None
            if cfg.tonapi_network != "mainnet":
                code = "GETGEMS_MAINNET_CANDIDATE_TESTNET_DENIED"
            elif data.get("isOffchain") is not False:
                code = "OFFCHAIN_OR_CUSTODIAL_EXECUTION_NOT_ONCHAIN_PROVABLE"
            elif (
                not asset
                or not collection
                or not isinstance(tx_hash, str)
                or not HASH.fullmatch(tx_hash)
            ):
                code = "ONCHAIN_TRANSACTION_IDENTITY_MISSING"
            elif not identity:
                code = "CANONICAL_IDENTITY_NOT_CONFIRMED"
            result = (
                (await verify(client, candidate, contract))
                if not code
                else {
                    "verification_status": "TONAPI_UNAVAILABLE",
                    "verification_reason": code,
                    "candidate_id": str(row.id),
                    "learning_sale_label_eligible": False,
                    "execution_amount": None,
                    "execution_price_verified": False,
                    "schema_version": VERSION,
                }
            )
            now = utcnow()
            fingerprint = digest(result)
            logical = (
                result.get("logical_execution_id")
                or row.payload.get("provider_event_key")
                or str(row.id)
            )
            # Known_at isn't part of uniqueness: retries of identical content are idempotent.
            content = {
                k: v
                for k, v in result.items()
                if k not in ("evidence_known_at", "ingested_at", "candidate_id")
            }
            record_key = digest([cfg.tonapi_network, VERSION, logical, content])
            reason = result["verification_reason"]
            next_due = None
            if reason == "CANONICAL_IDENTITY_NOT_CONFIRMED":
                next_due = now + timedelta(hours=1)
            elif reason in RETRYABLE:
                if (
                    reason in ("TONAPI_BUDGET_EXHAUSTED", "TONAPI_COOLDOWN", "TONAPI_RATE_LIMITED")
                    or attempts < 2
                ):
                    next_due = now + timedelta(
                        seconds=max(
                            cfg.tonapi_poll_seconds, client.cooldown_until - now.timestamp()
                        )
                    )
            async with sessions.begin() as session:
                await persist_market_evidence(
                    session,
                    [
                        {
                            "source": "tonapi",
                            "kind": "verification",
                            "record_key": record_key,
                            "gift_id": identity.canonical_gift_id if identity else None,
                            "collection_id": row.collection_id,
                            "source_asset_id": row.source_asset_id,
                            "source_collection_id": row.source_collection_id,
                            "event_at": row.event_at,
                            "observed_at": now,
                            "ingested_at": utcnow(),
                            "payload": {
                                **result,
                                "provider_candidate_id": str(row.id),
                                "raw_payload_digest": result.get("raw_payload_digest", fingerprint),
                            },
                        }
                    ],
                )
                await save_market_checkpoint(
                    session,
                    "tonapi",
                    "candidate:" + str(row.id),
                    {
                        "attempts": attempts + 1,
                        "next_due_at": next_due.isoformat() if next_due else None,
                        "reason": reason,
                        "policy_version": VERSION,
                    },
                    now,
                )
            state["verification_attempts"] = state.get("verification_attempts", 0) + 1
            if not prior_attempt:
                state["checked_candidates"] += 1
            status = str(result["verification_status"])
            state[status] = state.get(status, 0) + 1
            state["last_verification"] = now.isoformat()
            if reason in ("TONAPI_AUTH_REJECTED", "TONAPI_ACCESS_DENIED", "TONAPI_RATE_LIMITED"):
                state["status"] = reason
            state["cursor"] = [row.ingested_at.isoformat(), str(row.id)]
            if client.cooldown_until > now.timestamp():
                break
    state.update(
        mode="shadow",
        network=cfg.tonapi_network,
        policy_version=VERSION,
        learning_labels_created=0,
        execution_prices_verified=0,
        metrics=dict(client.metrics),
        hourly_request_budget=cfg.tonapi_hourly_request_budget,
        candidate_selection="bounded_recent_confirmed_priority_resumable_due_markers",
    )
    async with sessions.begin() as session:
        await save_market_checkpoint(session, "tonapi", "worker", state, utcnow())
        rate = await session.get(MarketplaceCheckpoint, ("tonapi", "rate"))
        if rate:
            await save_market_checkpoint(
                session,
                "tonapi",
                "rate",
                {**rate.state, "cooldown_until": client.cooldown_until},
                utcnow(),
            )
    return state


async def _run_worker(engine, sessions, cfg):
    client = TonapiClient(cfg)
    try:
        async with engine.connect() as lock:
            lock = await lock.execution_options(isolation_level="AUTOCOMMIT")
            if not await lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK}):
                return
            try:
                async with sessions() as session:
                    rate = await session.get(MarketplaceCheckpoint, ("tonapi", "rate"))
                    prior = await session.get(MarketplaceCheckpoint, ("tonapi", "worker"))
                    if rate:
                        client.cooldown_until = rate.state.get("cooldown_until", 0)
                    if prior:
                        client.metrics.update(prior.state.get("metrics", {}))
                while True:
                    try:
                        await cycle(sessions, cfg, client)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        # Failure is visible and isolated. Never log an HTTP exception body.
                        async with sessions.begin() as session:
                            prior = await session.get(MarketplaceCheckpoint, ("tonapi", "worker"))
                            await save_market_checkpoint(
                                session,
                                "tonapi",
                                "worker",
                                {**(prior.state if prior else {}), "status": "TONAPI_WORKER_ERROR"},
                                utcnow(),
                            )
                    await asyncio.sleep(cfg.tonapi_poll_seconds)
            finally:
                await lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK})
    finally:
        with suppress(Exception):
            await client.close()


async def run_worker(engine, sessions, cfg):
    while True:
        try:
            await _run_worker(engine, sessions, cfg)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # Reconnect finite-delay loop; no exception body enters logs.
        await asyncio.sleep(cfg.tonapi_poll_seconds)


def router(sessions, cfg):
    routes = APIRouter(prefix="/tonapi", tags=["shadow on-chain evidence"])

    async def read(at, evidence=False, limit=20):
        cutoff = at or utcnow()
        if cutoff > utcnow():
            raise HTTPException(422, "future_as_of_not_supported")
        try:
            async with asyncio.timeout(5), sessions.begin() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                if evidence:
                    rows = (
                        await session.scalars(
                            select(MarketplaceEvidence)
                            .where(
                                MarketplaceEvidence.source == "tonapi",
                                MarketplaceEvidence.kind == "verification",
                                MarketplaceEvidence.observed_at <= cutoff,
                                MarketplaceEvidence.ingested_at <= cutoff,
                            )
                            .order_by(MarketplaceEvidence.ingested_at.desc())
                            .limit(limit)
                        )
                    ).all()
                    return {
                        "as_of": cutoff,
                        "items": [
                            {
                                "evidence_id": str(r.id),
                                "known_at": r.ingested_at,
                                "result": r.payload,
                            }
                            for r in rows
                        ],
                        "may_have_more": len(rows) == limit,
                        "learning_sale_label_eligible": False,
                    }
                saved = await session.get(MarketplaceCheckpoint, ("tonapi", "worker"))
                state = saved.state if saved and saved.observed_at <= cutoff else {}
                stale = bool(
                    saved
                    and cfg.tonapi_enabled
                    and cfg.tonapi_api_key
                    and (cutoff - saved.observed_at).total_seconds() > 2 * cfg.tonapi_poll_seconds
                )
                return {
                    **state,
                    "as_of": cutoff,
                    "enabled": cfg.tonapi_enabled,
                    "status": "TONAPI_WORKER_STALE"
                    if stale
                    else state.get(
                        "status", "TONAPI_NOT_CONFIGURED" if not cfg.tonapi_api_key else "DISABLED"
                    ),
                    "mode": "shadow",
                    "learning_sale_label_eligible": False,
                    "status_basis": "current_checkpoint_not_historical_liveness",
                    "last_checkpoint": saved.observed_at if state else None,
                }
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "tonapi_storage_unavailable") from None

    @routes.get("/status")
    async def status(as_of: AwareDatetime | None = None):
        return await read(as_of)

    @routes.get("/evidence")
    async def evidence(
        as_of: AwareDatetime | None = None, limit: int = Query(default=20, ge=1, le=100)
    ):
        return await read(as_of, True, limit)

    return routes
