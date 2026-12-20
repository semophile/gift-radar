"""Bounded adapters for native Radar artifacts and explicit offline research artifacts."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import String, and_, cast, or_, select, text

from app.flip.storage import FlipArtifact
from app.getgems_flow.metrics import amount
from app.models import MarketplaceEvidence
from presentation.models import CandidateDTO, decimal_text, image_reference, stored_url

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "docs/evidence/getgems-policy-coverage-redesign-2026-10-20.json"


def clock(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("aware_clock_required")
    return result


def research_records(path=RESEARCH):
    if not path.is_file() or path.stat().st_size > 16_000_000:
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    available = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    names = {c["collection"]: c.get("name") for c in data.get("density", {}).get("collections", [])}
    records, seen = [], set()
    for record in data.get("walkforward", {}).get("frozen_signals", [])[:2000]:
        if not record.get("variant", "").startswith("RESEARCH_"):
            continue
        key = (record["asset"], record["collection"], record["cutoff"])
        if key in seen:
            continue
        seen.add(key)
        observed = clock(record.get("observed_at", record["cutoff"]))
        noticed = clock(record["cutoff"])
        positive = [
            v for v in record.get("outcomes", {}).values() if v.get("state") == "PROVIDER_SOLD"
        ]
        states = {v.get("state") for v in record.get("outcomes", {}).values()}
        status = (
            "PROVIDER_SOLD"
            if positive
            else "CANCELLED"
            if "PROVIDER_CANCELLED" in states
            else "REPRICED"
            if "OBSERVED_REPRICE" in states
            else "UNKNOWN"
        )
        dto = CandidateDTO(
            id=record["selection_id"],
            asset_address=record["asset"],
            collection_address=record["collection"],
            collection_name=names.get(record["collection"]),
            observed_at=observed,
            noticed_at=noticed,
            ask_ton=decimal_text(record.get("ask")),
            reference_ton=decimal_text(record.get("reference")),
            discount_pct=decimal_text(Decimal(record["discount"]) * 100)
            if record.get("discount") is not None
            else None,
            model=record.get("model"),
            backdrop=record.get("backdrop"),
            liquidity_regime=record.get("regime"),
            best_offer_ton=decimal_text(
                record.get("frozen_offer_context", {}).get("best_buyer_paid")
            ),
            evidence_tier=record.get("frozen_comparable_tier"),
            signal_type="RESEARCH_CANDIDATE",
            signal_reason="Offline research selection; not a buy recommendation",
            policy_version=record["variant"],
            status=status,
            getgems_url=stored_url(record.get("url"), record["asset"], record["collection"]),
            research_only=True,
            evidence_as_of=clock(data["walkforward"]["cutoff"]),
            timeline=[{"type": "OBSERVED", "at": record["cutoff"], "price_ton": record["ask"]}],
        )
        records.append((dto, available, positive[0].get("evidence_id") if positive else None))
    return records


class Reader:
    def __init__(self, sessions, stale_seconds, research_path=RESEARCH):
        self.sessions, self.stale_seconds = sessions, stale_seconds
        self.research = research_records(research_path)

    async def candidates(self, at, before=None, limit=51, identity=None):
        records = [
            d.model_copy(deep=True)
            for d, available, _ in self.research
            if available <= at and d.evidence_as_of <= at and (identity is None or d.id == identity)
        ]
        ids = {d.id: sold for d, _, sold in self.research}
        cancellations = {}
        async with self.sessions.begin() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='4000ms'"))
            query = select(FlipArtifact).where(
                FlipArtifact.version == "getgems-liquidity-v1",
                FlipArtifact.kind == "decision",
                FlipArtifact.observed_at <= at,
                FlipArtifact.ingested_at <= at,
                text(
                    "kind='decision' AND payload->'opportunity'->>'decision' "
                    "IN ('WATCH','STRONG_WATCH')"
                ),
            )
            if identity:
                try:
                    query = query.where(FlipArtifact.id == UUID(identity))
                except ValueError:
                    query = query.where(text("false"))
            if before:
                query = query.where(
                    or_(
                        FlipArtifact.ingested_at < before[0],
                        and_(
                            FlipArtifact.ingested_at == before[0],
                            cast(FlipArtifact.id, String) < before[1],
                        ),
                    )
                )
            native = (
                await session.scalars(
                    query.order_by(FlipArtifact.ingested_at.desc(), FlipArtifact.id.desc()).limit(
                        limit + 1
                    )
                )
            ).all()
            for row in native:
                p = row.payload
                if p.get("market") != "getgems" or p.get("basis") != "getgems_provider_liquidity":
                    continue
                outcome = (
                    await session.scalars(
                        select(FlipArtifact)
                        .where(
                            FlipArtifact.parent_id == row.id,
                            FlipArtifact.kind == "outcome",
                            FlipArtifact.version == "getgems-matched-controls-v1",
                            FlipArtifact.payload["group"].as_string() == "selected",
                            FlipArtifact.observed_at <= at,
                            FlipArtifact.ingested_at <= at,
                        )
                        .order_by(FlipArtifact.ingested_at.desc())
                        .limit(1)
                    )
                ).first()
                if outcome:
                    reported = outcome.payload.get("provider_sold_evidence_ids", [])
                    if reported:
                        ids[str(row.id)] = reported[0]
                    cancelled = outcome.payload.get("cancel_evidence_ids", [])
                    if cancelled:
                        cancellations[str(row.id)] = cancelled[0]
                flow = p.get("liquidity", {}).get("windows", {})
                records.append(
                    CandidateDTO(
                        id=str(row.id),
                        asset_address=p["source_asset_id"],
                        collection_address=p["source_collection_id"],
                        observed_at=clock(p["observed_at"]),
                        noticed_at=row.ingested_at,
                        ask_ton=decimal_text(p.get("ask")),
                        reference_ton=decimal_text(p.get("reference_price")),
                        discount_pct=decimal_text(Decimal(str(p["evaluation"]["discount"])) * 100)
                        if p.get("evaluation", {}).get("discount") is not None
                        else None,
                        sold_1h=flow.get("1h", {}).get("sales_count"),
                        sold_6h=flow.get("6h", {}).get("sales_count"),
                        sold_24h=flow.get("24h", {}).get("sales_count"),
                        evidence_tier=p.get("comparables", {}).get("tier"),
                        signal_type="HOT_FLOW"
                        if p.get("liquidity_decision") == "HOT_FLOW"
                        else "WATCH",
                        signal_reason="; ".join(p.get("reasons", [])[:8]) or None,
                        policy_version=row.version,
                        research_only=False,
                        evidence_as_of=clock(p["knowledge_cutoff"]),
                        best_offer_ton=decimal_text(
                            p.get("context", {}).get("offers", {}).get("best_buyer_paid")
                        ),
                        getgems_url=stored_url(
                            p.get("listing_url"), p["source_asset_id"], p["source_collection_id"]
                        ),
                    )
                )
            records = sorted(
                [d for d in records if not before or (d.noticed_at, d.id) < before],
                key=lambda d: (d.noticed_at, d.id),
                reverse=True,
            )[:limit]
            # Enrichment is bounded per page; no scan of the snapshot history.
            for dto in records:
                known = min(dto.evidence_as_of if not dto.research_only else dto.noticed_at, at)
                metadata = (
                    await session.scalars(
                        select(MarketplaceEvidence)
                        .where(
                            MarketplaceEvidence.source == "getgems",
                            MarketplaceEvidence.source_asset_id == dto.asset_address,
                            MarketplaceEvidence.source_collection_id == dto.collection_address,
                            MarketplaceEvidence.kind.in_(("nft_metadata", "listing_quote")),
                            MarketplaceEvidence.observed_at <= known,
                            MarketplaceEvidence.ingested_at <= known,
                        )
                        .order_by(MarketplaceEvidence.observed_at.desc())
                        .limit(1)
                    )
                ).first()
                if metadata:
                    data = metadata.payload.get("data", {})
                    if (
                        data.get("address", data.get("nftAddress")) == dto.asset_address
                        and data.get("collectionAddress") == dto.collection_address
                    ):
                        dto.gift_name = (
                            data.get("name") if isinstance(data.get("name"), str) else None
                        )
                        number = data.get("number")
                        dto.gift_number = number if type(number) is int else None
                        dto.image_url = image_reference(data.get("image") or data.get("imageUrl"))
                        for attr in data.get("attributes", []):
                            if not isinstance(attr, dict):
                                continue
                            key = attr.get("traitType", attr.get("trait_type"))
                            value = attr.get("value")
                            if isinstance(value, str) and key in ("Model", "Backdrop"):
                                setattr(dto, key.lower(), value)
                if (
                    not dto.research_only
                    and (at - dto.observed_at).total_seconds() <= self.stale_seconds
                ):
                    quote = (
                        await session.scalars(
                            select(MarketplaceEvidence)
                            .where(
                                MarketplaceEvidence.source == "getgems",
                                MarketplaceEvidence.kind == "listing_quote",
                                MarketplaceEvidence.source_asset_id == dto.asset_address,
                                MarketplaceEvidence.source_collection_id == dto.collection_address,
                                MarketplaceEvidence.observed_at <= at,
                                MarketplaceEvidence.ingested_at <= at,
                            )
                            .order_by(MarketplaceEvidence.observed_at.desc())
                            .limit(1)
                        )
                    ).first()
                    if quote and (at - quote.observed_at).total_seconds() <= self.stale_seconds:
                        sale = quote.payload.get("data", {}).get("sale", {})
                        currency, price, _ = amount(
                            {"currency": sale.get("currency"), "priceNano": sale.get("fullPrice")}
                        )
                        if (
                            sale.get("type") == "FixPriceSale"
                            and currency == "TON"
                            and decimal_text(price) == dto.ask_ton
                        ):
                            later = await session.scalar(
                                select(MarketplaceEvidence.id)
                                .where(
                                    MarketplaceEvidence.source == "getgems",
                                    MarketplaceEvidence.source_asset_id == dto.asset_address,
                                    MarketplaceEvidence.source_collection_id
                                    == dto.collection_address,
                                    MarketplaceEvidence.kind.in_(
                                        ("history_sold", "history_cancelSale")
                                    ),
                                    MarketplaceEvidence.event_at >= quote.observed_at,
                                    MarketplaceEvidence.event_at <= at,
                                    MarketplaceEvidence.observed_at <= at,
                                    MarketplaceEvidence.ingested_at <= at,
                                )
                                .limit(1)
                            )
                            if later is None:
                                dto.status = "OBSERVING"
                sold_id = ids.get(dto.id)
                if sold_id:
                    evidence = await session.get(MarketplaceEvidence, UUID(sold_id))
                    if (
                        evidence
                        and evidence.source == "getgems"
                        and evidence.kind == "history_sold"
                        and evidence.source_asset_id == dto.asset_address
                        and evidence.source_collection_id == dto.collection_address
                        and max(evidence.observed_at, evidence.ingested_at)
                        <= (dto.evidence_as_of if dto.research_only else at)
                        and evidence.event_at
                        and dto.noticed_at < evidence.event_at <= at
                    ):
                        currency, price, _ = amount(
                            evidence.payload.get("data", {}).get("typeData", {})
                        )
                        dto.status = "PROVIDER_SOLD"
                        dto.provider_sold_at = evidence.event_at
                        dto.provider_sold_price_ton = (
                            decimal_text(price) if currency == "TON" else None
                        )
                        dto.time_to_provider_sale_seconds = (
                            evidence.event_at - dto.noticed_at
                        ).total_seconds()
                        dto.timeline.append(
                            {
                                "type": "PROVIDER_SOLD",
                                "at": evidence.event_at.isoformat(),
                                "price_ton": dto.provider_sold_price_ton,
                            }
                        )
                cancellation = cancellations.get(dto.id)
                if cancellation and dto.status != "PROVIDER_SOLD":
                    record = await session.get(MarketplaceEvidence, UUID(cancellation))
                    if (
                        record
                        and record.source == "getgems"
                        and record.kind == "history_cancelSale"
                        and record.source_asset_id == dto.asset_address
                        and record.source_collection_id == dto.collection_address
                        and record.event_at
                        and dto.observed_at < record.event_at <= at
                        and max(record.observed_at, record.ingested_at) <= at
                    ):
                        dto.status = "CANCELLED"
                        dto.cancelled_at = record.event_at
                        dto.timeline.append(
                            {
                                "type": "CANCELLED",
                                "at": record.event_at.isoformat(),
                                "price_ton": None,
                            }
                        )
            return records
