"""Frozen non-selected native controls and censored provider follow-up.

No marketplace calls; outcomes describe observed provider reports, never executions
or profits. Original decisions and matching are never recomputed during follow-up.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select

from app.flip.repository import append_artifact
from app.getgems_flow.metrics import Candidate, Event, amount, latest
from app.models import MarketplaceEvidence

VERSION = "getgems-matched-controls-v1"
HORIZONS = {"1h": 3600, "6h": 21600, "24h": 86400, "3d": 259200, "7d": 604800}


def freeze_controls(
    target: Candidate,
    candidates: Iterable[Candidate],
    cutoff: datetime,
    *,
    excluded_assets: set[str],
    maximum: int,
    stale_seconds: float,
    evidence_by_asset: Mapping[str, Iterable[str]],
    metadata_known_at: Mapping[str, datetime],
    selection_reasons: Mapping[str, Iterable[str]],
) -> list[dict]:
    """Nearest price ranks within exact Model/Backdrop cohort, without a price band.

    Caller must evaluate the complete bounded candidate universe first and supply
    every eligible WATCH asset, including those not selected due to output caps.
    Missing causal metadata/evidence/rejection rationale cannot become controls.
    """
    if maximum < 0 or stale_seconds < 0:
        raise ValueError("invalid_control_bounds")
    if not target.model or not target.backdrop:
        return []
    unique: dict[str, Candidate] = {}
    for item in candidates:
        known_at = metadata_known_at.get(item.asset)
        if (
            item.asset == target.asset
            or item.asset in excluded_assets
            or (item.collection, item.currency, item.model, item.backdrop)
            != (target.collection, target.currency, target.model, target.backdrop)
            or max(item.observed_at, item.ingested_at) > cutoff
            or (cutoff - item.observed_at).total_seconds() > stale_seconds
            or known_at is None
            or known_at > cutoff
            or not evidence_by_asset.get(item.asset)
            or not selection_reasons.get(item.asset)
        ):
            continue
        previous = unique.get(item.asset)
        if previous is None or (item.ingested_at, item.observed_at, str(item.ask)) > (
            previous.ingested_at,
            previous.observed_at,
            str(previous.ask),
        ):
            unique[item.asset] = item
    ranked = sorted(
        unique.values(),
        key=lambda item: (abs((item.ask / target.ask).ln()), item.asset),
    )
    return [
        {
            "source_asset_id": item.asset,
            "source_collection_id": item.collection,
            "source_evidence_ids": sorted(set(evidence_by_asset[item.asset])),
            "listing_url": item.listing_url,
            "ask": str(item.ask),
            "currency": item.currency,
            "model": item.model,
            "backdrop": item.backdrop,
            "observed_at": item.observed_at.isoformat(),
            "ingested_at": item.ingested_at.isoformat(),
            "metadata_known_at": metadata_known_at[item.asset].isoformat(),
            "knowledge_cutoff": cutoff.isoformat(),
            "matching_version": VERSION,
            "match_distance": str(abs((item.ask / target.ask).ln())),
            "price_distance_basis": "absolute_log_ask_ratio_nearest_rank_no_price_band",
            "match_rank": rank,
            "selection_decision": "NOT_WATCH",
            "selection_reasons": list(selection_reasons[item.asset]),
            "basis": "observed_ask_control_not_sale",
        }
        for rank, item in enumerate(ranked[:maximum], 1)
    ]


def followup(frozen: dict, events: tuple[Event, ...], evaluated_at: datetime, horizon: str) -> dict:
    """As-of provider events; absent observations remain unknown/right-censored."""
    start = datetime.fromisoformat(frozen["knowledge_cutoff"])
    end = start + timedelta(seconds=HORIZONS[horizon])
    cutoff = min(end, evaluated_at)
    rows = tuple(
        event
        for event in latest(events, evaluated_at)
        if event.asset == frozen["source_asset_id"]
        and event.collection == frozen["source_collection_id"]
        and start < event.event_at <= cutoff
        and max(event.observed_at, event.ingested_at) <= evaluated_at
    )
    sold = [e for e in rows if e.kind == "history_sold"]
    cancelled = [e for e in rows if e.kind == "history_cancelSale"]
    repriced = [e for e in rows if e.kind in ("history_putUpForSale", "history_changePrice")]
    return {
        "source_asset_id": frozen["source_asset_id"],
        "source_collection_id": frozen["source_collection_id"],
        "knowledge_cutoff": start.isoformat(),
        "evaluated_at": evaluated_at.isoformat(),
        "horizon": horizon,
        "horizon_end": end.isoformat(),
        "mature": evaluated_at >= end,
        "status": "PROVIDER_EVENTS_OBSERVED" if rows else "UNKNOWN_RIGHT_CENSORED",
        "coverage_complete": False,
        "provider_sold_evidence_ids": [e.evidence_id for e in sold],
        "cancel_evidence_ids": [e.evidence_id for e in cancelled],
        "listing_or_reprice_evidence_ids": [e.evidence_id for e in repriced],
        "provider_sale_prices": [
            {"evidence_id": e.evidence_id, "price": str(e.price), "currency": e.currency}
            for e in sold
            if e.price is not None and e.currency is not None
        ],
        "execution_confirmed": False,
        "profit": None,
        "sale_absence_proven": False,
    }


def compare_outcomes(outcomes: Iterable[dict]) -> dict:
    """Matched mature observed-hit lower bounds; censored records are not negatives."""
    groups: dict[tuple[str, str, str], dict[str, dict]] = {}
    for row in outcomes:
        if (
            row.get("mature") is not True
            or row.get("group") not in ("selected", "control")
            or not row.get("pair_key")
            or row.get("horizon") not in HORIZONS
            or not row.get("knowledge_cutoff")
            or not row.get("source_asset_id")
        ):
            continue
        key = (row["pair_key"], row["horizon"], row["knowledge_cutoff"])
        members = groups.setdefault(key, {})
        member = row["group"] + ":" + row["source_asset_id"]
        old = members.get(member)
        if old is None or row.get("evaluated_at", "") > old.get("evaluated_at", ""):
            members[member] = row

    def summary(rows):
        hits = sum(bool(row.get("provider_sold_evidence_ids")) for row in rows)
        return {
            "all_mature_observed_members": len(rows),
            "observed_provider_sold_hits": hits,
            "sale_outcome_unknown_or_right_censored": len(rows) - hits,
            "certified_no_sale": 0,
            "observed_hit_lower_bound": str(Decimal(hits) / len(rows)) if rows else None,
            "denominator_basis": "all_mature_members_including_unknown_not_complete_outcomes",
            "coverage_complete": False,
            "negative_labels": 0,
        }

    pairs = []
    unpaired = []
    for (pair_key, horizon, cutoff), members in sorted(groups.items()):
        selected = [row for row in members.values() if row["group"] == "selected"]
        selected_ids = {row["source_asset_id"] for row in selected}
        controls = [
            row
            for row in members.values()
            if row["group"] == "control" and row["source_asset_id"] not in selected_ids
        ]
        paired = (
            len(selected) == 1
            and bool(controls)
            and selected[0].get("control_status") != "UNAVAILABLE"
        )
        result = {
            "pair_key": pair_key,
            "horizon": horizon,
            "knowledge_cutoff": cutoff,
            "paired": paired,
            "included_in_matched_comparison": paired,
            "selected": summary(selected),
            "controls": summary(controls),
        }
        if paired:
            pairs.append(result)
        else:
            result["research_coverage"] = "UNKNOWN_CONTROL_COVERAGE"
            unpaired.append(result)
    return {
        "basis": "matched_observed_provider_hits_only_not_profit_or_execution",
        "pairs": pairs,
        "paired_groups": len(pairs),
        "unpaired_groups": len(unpaired),
        "unpaired_signal_outcomes": unpaired,
        "coverage_complete": False,
        "edge_established": False,
    }


def research_coverage(decisions: Iterable[dict]) -> dict:
    """Signal experiment coverage is independent of signal eligibility or outcomes."""
    selected: dict[tuple, dict] = {}
    for index, row in enumerate(decisions):
        if row.get("opportunity", {}).get("decision") not in ("WATCH", "STRONG_WATCH"):
            continue
        key = (
            (row["id"],)
            if row.get("id")
            else (
                row.get("source_asset_id"),
                row.get("knowledge_cutoff"),
                index,
            )
        )
        selected[key] = row
    matched = 0
    for row in selected.values():
        valid = any(
            control.get("source_asset_id")
            and control.get("source_asset_id") != row.get("source_asset_id")
            and all(
                control.get(key) == row.get(key)
                for key in (
                    "source_collection_id",
                    "currency",
                    "knowledge_cutoff",
                )
            )
            for control in row.get("controls", [])
        )
        matched += valid and row.get("control_status") != "UNAVAILABLE"
    count = len(selected)
    return {
        "signals_total": count,
        "signals_with_controls": matched,
        "signals_without_controls": count - matched,
        "control_match_rate": str(Decimal(matched) / count) if count else None,
        "without_controls_basis": "UNKNOWN_RESEARCH_COVERAGE_NOT_NEGATIVE_OUTCOME",
        "control_availability_gates_signal": False,
    }


def outcome_digest(payload: dict) -> str:
    """Stable economic evidence revision; polling clock is not new information."""
    content = {key: value for key, value in payload.items() if key != "evaluated_at"}
    return hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


async def append_control_outcomes(
    session, decision, evaluated_at: datetime, *, maximum_rows: int = 2000
) -> int:
    """Bounded immutable follow-up for frozen controls; no scans or network I/O."""
    if not 1 <= maximum_rows <= 10000:
        raise ValueError("control_outcome_capacity")
    if max(decision.observed_at, decision.ingested_at) > evaluated_at:
        return 0
    payload = decision.payload
    required = ("source_asset_id", "source_collection_id", "ask", "currency", "knowledge_cutoff")
    if not all(payload.get(key) is not None for key in required):
        return 0
    target = {key: payload[key] for key in required}
    target["listing_url"] = payload.get("listing_url")
    target["source_evidence_ids"] = payload.get("evidence_ids", [])
    for field_name in ("observed_at", "ingested_at", "metadata_known_at", "reasons", "opportunity"):
        target[field_name] = payload.get(field_name)
    target["selection_decision"] = payload.get("opportunity", {}).get("decision")
    target["matching_version"] = VERSION
    target_cutoff = datetime.fromisoformat(target["knowledge_cutoff"])
    if target_cutoff > evaluated_at:
        return 0
    written = 0
    # Workload bound is a research sampling cap, never an eligibility threshold.
    members = [("selected", target)]
    seen = {target["source_asset_id"]}
    for frozen in payload.get("controls", [])[:3]:
        if (
            frozen.get("knowledge_cutoff") == target["knowledge_cutoff"]
            and frozen.get("source_asset_id") not in seen
            and frozen.get("source_collection_id") == target["source_collection_id"]
            and frozen.get("currency") == target["currency"]
        ):
            members.append(("control", frozen))
            seen.add(frozen["source_asset_id"])
    for group, frozen in members:
        start = datetime.fromisoformat(frozen["knowledge_cutoff"])
        end = min(evaluated_at, start + timedelta(days=7))
        rows = (
            await session.scalars(
                select(MarketplaceEvidence)
                .where(
                    MarketplaceEvidence.source == "getgems",
                    MarketplaceEvidence.source_asset_id == frozen["source_asset_id"],
                    MarketplaceEvidence.source_collection_id == frozen["source_collection_id"],
                    MarketplaceEvidence.kind.in_(
                        (
                            "history_sold",
                            "history_cancelSale",
                            "history_putUpForSale",
                            "history_changePrice",
                        )
                    ),
                    MarketplaceEvidence.event_at > start,
                    MarketplaceEvidence.event_at <= end,
                    MarketplaceEvidence.observed_at <= evaluated_at,
                    MarketplaceEvidence.ingested_at <= evaluated_at,
                )
                .order_by(MarketplaceEvidence.ingested_at.desc(), MarketplaceEvidence.id.desc())
                .limit(maximum_rows + 1)
            )
        ).all()
        if len(rows) > maximum_rows:
            continue  # No bounded truncation is interpreted as a complete negative.
        events = []
        for row in rows:
            currency, price, _ = amount(row.payload.get("data", {}).get("typeData", {}))
            events.append(
                Event(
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
                )
            )
        for horizon, seconds in HORIZONS.items():
            if evaluated_at < start + timedelta(seconds=seconds):
                continue
            result = followup(frozen, tuple(events), evaluated_at, horizon)
            result.update(
                {
                    "basis": "frozen_matched_provider_followup",
                    "matching": frozen,
                    "group": group,
                    "pair_key": str(decision.id),
                    "decision_id": str(decision.id),
                    "selected_source_asset_id": target["source_asset_id"],
                    "comparison_basis": "provider_reports_observed_coverage_not_execution",
                    "control_status": "MATCHED" if len(members) > 1 else "UNAVAILABLE",
                    "included_in_matched_comparison": len(members) > 1,
                }
            )
            digest = outcome_digest(result)
            result["economic_content_digest"] = digest
            key = uuid5(
                NAMESPACE_URL,
                f"{VERSION}:{decision.id}:{frozen['source_asset_id']}:{horizon}:{digest}",
            )
            written += await append_artifact(
                session,
                key=key,
                kind="outcome",
                payload=result,
                parent_id=decision.id,
                version=VERSION,
                observed_at=evaluated_at,
            )
    return written
