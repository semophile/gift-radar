"""Database contract. History tables are append-only; projections may be updated."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.domain import utcnow


class Base(DeclarativeBase):
    pass


class Id:
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)


class History(Id):
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class Marketplace(Base):
    __tablename__ = "marketplaces"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))


class CollectionRow(Base):
    __tablename__ = "collections"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str] = mapped_column(String(256))


class Gift(Base, Id):
    __tablename__ = "gifts"
    canonical_key: Mapped[str] = mapped_column(String(256), unique=True)
    telegram_slug: Mapped[str | None] = mapped_column(String(256), unique=True)
    telegram_gift_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    collection_verified: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    __table_args__ = (
        Index(
            "uq_verified_collection_number",
            "collection_id",
            "number",
            unique=True,
            postgresql_where=text("collection_verified"),
        ),
    )


class CollectionAlias(Base, Id):
    __tablename__ = "collection_aliases"
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    source_collection_id: Mapped[str] = mapped_column(String(128))
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"))
    mapping_evidence: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("source", "source_collection_id"),)


class GiftAlias(Base, Id):
    __tablename__ = "gift_aliases"
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    source_gift_id: Mapped[str] = mapped_column(String(256))
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    __table_args__ = (UniqueConstraint("source", "source_gift_id"),)


class GiftAttribute(Base, History):
    __tablename__ = "gift_attributes"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"), index=True)
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    kind: Mapped[str] = mapped_column(String(16))
    source_id: Mapped[str] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(256))
    rarity_permille: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        UniqueConstraint("gift_id", "source", "kind", "observed_at"),
        CheckConstraint("rarity_permille BETWEEN 0 AND 1000"),
    )


class Listing(Base, Id):
    __tablename__ = "listings"
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    source_listing_id: Mapped[str] = mapped_column(String(256))
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"), index=True)
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"), index=True)
    currency: Mapped[str] = mapped_column(String(8))
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("source", "source_listing_id"),)


class CollectorRun(Base, Id):
    __tablename__ = "collector_runs"
    source: Mapped[str] = mapped_column(String(64), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), default="running")
    records_seen: Mapped[int] = mapped_column(Integer, default=0)
    records_created: Mapped[int] = mapped_column(Integer, default=0)
    records_updated: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(128))


class ListingSnapshot(Base, History):
    __tablename__ = "listing_snapshots"
    listing_id: Mapped[UUID] = mapped_column(ForeignKey("listings.id"), index=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("collector_runs.id"))
    status: Mapped[str] = mapped_column(String(32))
    currency: Mapped[str] = mapped_column(String(8))
    raw_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 9))
    price: Mapped[Decimal | None] = mapped_column(Numeric(38, 9))
    price_ton: Mapped[Decimal | None] = mapped_column(Numeric(38, 9))
    price_usd: Mapped[Decimal | None] = mapped_column(Numeric(38, 9))
    seller: Mapped[str | None] = mapped_column(String(256))
    listed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    listing_url: Mapped[str | None] = mapped_column(String(512))
    provenance: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    __table_args__ = (
        UniqueConstraint("listing_id", "observed_at"),
        CheckConstraint("price >= 0"),
        Index("ix_listing_history_asof", "listing_id", "observed_at", "ingested_at"),
        Index(
            "ix_listing_currency_latest",
            "listing_id",
            "currency",
            text("observed_at DESC"),
            text("ingested_at DESC"),
            postgresql_include=["id", "price", "status", "run_id"],
        ),
        Index("ix_listing_observation_clock", "observed_at", "ingested_at", "listing_id"),
        Index(
            "ix_listing_growth_clock",
            "ingested_at",
            "observed_at",
            "listing_id",
            postgresql_include=["currency"],
        ),
        Index(
            "ix_listing_missing_asof",
            "listing_id",
            "observed_at",
            "ingested_at",
            postgresql_where=text("status = 'missing_unconfirmed'"),
        ),
        Index(
            "ix_listing_official_identity_clock",
            "listing_id",
            "observed_at",
            "ingested_at",
            postgresql_where=text(
                r"listing_url ~ '^https://t\.me/nft/[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$'"
            ),
        ),
    )


class CollectionSnapshot(Base, History):
    __tablename__ = "collection_snapshots"
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("collector_runs.id"))
    currency: Mapped[str] = mapped_column(String(8))
    complete: Mapped[bool] = mapped_column(Boolean)
    metrics: Mapped[dict] = mapped_column(JSON)
    quality: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    __table_args__ = (UniqueConstraint("source", "collection_id", "currency", "observed_at"),)


class Sale(Base, History):
    __tablename__ = "sales"
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    source_event_id: Mapped[str] = mapped_column(String(256))
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    currency: Mapped[str] = mapped_column(String(8))
    price: Mapped[Decimal] = mapped_column(Numeric(38, 9))
    evidence: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("source", "source_event_id"), CheckConstraint("price >= 0"))


class Offer(Base, History):
    __tablename__ = "offers"
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    source_offer_id: Mapped[str] = mapped_column(String(256))
    gift_id: Mapped[UUID | None] = mapped_column(ForeignKey("gifts.id"))
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"))
    currency: Mapped[str] = mapped_column(String(8))
    price: Mapped[Decimal] = mapped_column(Numeric(38, 9))
    status: Mapped[str] = mapped_column(String(32))
    __table_args__ = (UniqueConstraint("source", "source_offer_id", "observed_at"),)


class AttributeSnapshot(Base, History):
    __tablename__ = "attribute_snapshots"
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"))
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    attributes: Mapped[dict] = mapped_column(JSON)
    currency: Mapped[str] = mapped_column(String(8))
    metrics: Mapped[dict] = mapped_column(JSON)


class MarketSnapshot(Base, History):
    __tablename__ = "market_snapshots"
    source: Mapped[str] = mapped_column(ForeignKey("marketplaces.id"))
    currency: Mapped[str] = mapped_column(String(8))
    metrics: Mapped[dict] = mapped_column(JSON)


class StrategyRun(Base, Id):
    __tablename__ = "strategy_runs"
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    version: Mapped[str] = mapped_column(String(128))
    parameters: Mapped[dict] = mapped_column(JSON)


class Signal(Base, History):
    __tablename__ = "signals"
    strategy_run_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_runs.id"))
    listing_id: Mapped[UUID] = mapped_column(ForeignKey("listings.id"))
    decomposition: Mapped[dict] = mapped_column(JSON)


class ModelPrediction(Base, History):
    __tablename__ = "model_predictions"
    strategy_run_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_runs.id"))
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    model_version: Mapped[str] = mapped_column(String(128))
    prediction: Mapped[dict] = mapped_column(JSON)


class PaperOrder(Base, History):
    __tablename__ = "paper_orders"
    strategy_run_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_runs.id"))
    listing_id: Mapped[UUID] = mapped_column(ForeignKey("listings.id"))
    state: Mapped[str] = mapped_column(String(32))
    assumptions: Mapped[dict] = mapped_column(JSON)


class PaperPosition(Base, Id):
    __tablename__ = "paper_positions"
    order_id: Mapped[UUID] = mapped_column(ForeignKey("paper_orders.id"))
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(32))


class PaperTrade(Base, History):
    __tablename__ = "paper_trades"
    position_id: Mapped[UUID] = mapped_column(ForeignKey("paper_positions.id"))
    currency: Mapped[str] = mapped_column(String(8))
    price: Mapped[Decimal] = mapped_column(Numeric(38, 9))
    fees: Mapped[Decimal | None] = mapped_column(Numeric(38, 9))
    execution_evidence: Mapped[dict] = mapped_column(JSON)


class SimulationArtifact(Base):
    __tablename__ = "simulation_artifacts"
    run_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_runs.id"), primary_key=True)
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"), index=True)
    currency: Mapped[str] = mapped_column(String(8))
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    payload: Mapped[dict] = mapped_column(JSON)


class SystemEvent(Base, History):
    __tablename__ = "system_events"
    kind: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSON)


class MarketplaceEvidence(Base, History):
    """Sanitized provider facts; sale reports are not verified execution receipts."""

    __tablename__ = "marketplace_evidence"
    source: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    record_key: Mapped[str] = mapped_column(String(160))
    source_asset_id: Mapped[str | None] = mapped_column(String(128), index=True)
    source_collection_id: Mapped[str | None] = mapped_column(String(128), index=True)
    gift_id: Mapped[UUID | None] = mapped_column(ForeignKey("gifts.id"), index=True)
    collection_id: Mapped[str | None] = mapped_column(ForeignKey("collections.id"), index=True)
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        Index(
            "ix_marketplace_evidence_status_clock",
            "source",
            "kind",
            "observed_at",
            "ingested_at",
            postgresql_include=["gift_id"],
        ),
        UniqueConstraint("source", "kind", "record_key"),
        CheckConstraint("ingested_at >= observed_at", name="marketplace_evidence_knowledge_clock"),
        CheckConstraint(
            "event_at IS NULL OR event_at <= observed_at", name="marketplace_evidence_event_clock"
        ),
    )


class MarketplaceCheckpoint(Base):
    """Restart-safe scan cursor projection, distinct from immutable evidence history."""

    __tablename__ = "marketplace_checkpoints"
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(128), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[dict] = mapped_column(JSON)


class CollectorState(Base):
    __tablename__ = "collector_states"
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column()
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(32))
    interval_seconds: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    error_code: Mapped[str | None] = mapped_column(String(128))


class ResearchArtifact(Base, Id):
    __tablename__ = "research_artifacts"
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id"), index=True)
    currency: Mapped[str] = mapped_column(String(8))
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    split: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    payload: Mapped[dict] = mapped_column(JSON)


class LearningArtifact(Base, Id):
    __tablename__ = "learning_artifacts"
    kind: Mapped[str] = mapped_column(String(32))
    collection_id: Mapped[str | None] = mapped_column(ForeignKey("collections.id"))
    currency: Mapped[str | None] = mapped_column(String(8))
    horizon_seconds: Mapped[int | None] = mapped_column(Integer)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    target_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("learning_artifacts.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    payload: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        Index(
            "ix_learning_scope",
            "kind",
            "collection_id",
            "currency",
            "horizon_seconds",
            "recorded_at",
        ),
        Index("ix_learning_due", "kind", "target_at"),
        Index(
            "ix_learning_pending_clock",
            "kind",
            "target_at",
            "id",
            postgresql_include=["recorded_at"],
        ),
        Index("ix_learning_kind_recorded", "kind", "recorded_at", "id"),
        UniqueConstraint("kind", "parent_id", name="uq_learning_parent_kind"),
        CheckConstraint(
            "kind IN ('model', 'forecast', 'evaluation', 'worker')", name="learning_kind"
        ),
        CheckConstraint("recorded_at >= as_of", name="learning_recording_clock"),
    )


class ValueInfoRun(Base, Id):
    """Operational state only. Historical provider observations are separate."""

    __tablename__ = "value_info_runs"
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32))
    attempted: Mapped[int] = mapped_column(Integer, default=0)
    saved: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (Index("ix_value_info_runs_started", "started_at"),)


class ProviderReportedLastSaleRow(Base, History):
    """A latest-sale claim. Never inserted into the verified transaction Sale table."""

    __tablename__ = "provider_reported_last_sales"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    source: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    currency: Mapped[str] = mapped_column(String(3))
    price_minor: Mapped[int] = mapped_column(BigInteger)
    venue: Mapped[str] = mapped_column(String(32))
    evidence: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        # Converted fiat quotations can change on repeated polls. They are not new sales.
        UniqueConstraint(
            "gift_id", "source", "occurred_at", "venue", name="uq_provider_last_sale_event"
        ),
        CheckConstraint("price_minor >= 0", name="provider_sale_nonnegative"),
        CheckConstraint("ingested_at >= observed_at", name="provider_sale_recording_clock"),
        CheckConstraint("occurred_at <= observed_at", name="provider_sale_event_clock"),
        Index("ix_provider_sale_asof", "gift_id", "observed_at", "ingested_at"),
    )


class ProviderValueSnapshot(Base, History):
    __tablename__ = "provider_value_snapshots"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("value_info_runs.id"))
    source: Mapped[str] = mapped_column(String(64))
    currency: Mapped[str] = mapped_column(String(3))
    estimates: Mapped[dict] = mapped_column(JSON)
    reported_sale_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("provider_reported_last_sales.id")
    )
    reported_sale_quote_minor: Mapped[int | None] = mapped_column(BigInteger)
    quality: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("gift_id", "source", "observed_at", name="uq_provider_value_poll"),
        CheckConstraint("ingested_at >= observed_at", name="provider_value_recording_clock"),
        Index("ix_provider_value_asof", "gift_id", "observed_at", "ingested_at"),
    )


class OfficialSaleEvidence(Base, History):
    """New provider-reported transition, with native execution price independently unknown."""

    __tablename__ = "official_sale_evidence"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    currency: Mapped[str] = mapped_column(String(3))
    price_minor: Mapped[int] = mapped_column(BigInteger)
    venue: Mapped[str] = mapped_column(String(32))
    baseline_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("provider_value_snapshots.id"))
    provider_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("provider_value_snapshots.id"))
    classification: Mapped[str] = mapped_column(String(64))
    native_execution_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 9))
    native_execution_currency: Mapped[str | None] = mapped_column(String(8))
    evidence: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("gift_id", "event_at", "venue", name="uq_official_sale_transition"),
        CheckConstraint("ingested_at >= observed_at", name="official_sale_knowledge_clock"),
        CheckConstraint("event_at <= observed_at", name="official_sale_event_clock"),
        CheckConstraint("price_minor >= 0", name="official_sale_nonnegative"),
        Index("ix_official_sale_asof", "gift_id", "observed_at", "ingested_at"),
    )


class OwnerObservation(Base, History):
    __tablename__ = "gift_owner_observations"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    telegram_slug: Mapped[str] = mapped_column(String(256))
    telegram_gift_id: Mapped[str] = mapped_column(String(64))
    collection_id: Mapped[str] = mapped_column(String(128))
    number: Mapped[int] = mapped_column(Integer)
    owner_fingerprint: Mapped[str | None] = mapped_column(String(64))
    owner_changed: Mapped[bool] = mapped_column(Boolean)
    attributes: Mapped[list] = mapped_column(JSON)
    native_asks: Mapped[list] = mapped_column(JSON)
    quality: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("gift_id", "observed_at", name="uq_owner_observation"),
        CheckConstraint("ingested_at >= observed_at", name="owner_knowledge_clock"),
        Index("ix_owner_asof", "gift_id", "observed_at", "ingested_at"),
    )


class ValueInfoAttempt(Base, History):
    """Durable pre-invocation reservation; counts failed/disconnected retries too."""

    __tablename__ = "value_info_attempts"
    gift_id: Mapped[UUID] = mapped_column(ForeignKey("gifts.id"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("value_info_runs.id"))
    method: Mapped[str] = mapped_column(String(64))
    __table_args__ = (
        Index("ix_value_attempt_budget", "observed_at", "run_id"),
        Index("ix_value_attempt_gift", "gift_id", "observed_at"),
        CheckConstraint("ingested_at >= observed_at", name="value_attempt_clock"),
    )


class SaleResearchArtifact(Base, History):
    __tablename__ = "sale_research_artifacts"
    scope: Mapped[str] = mapped_column(String(160))
    bucket: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("scope", "bucket", name="uq_sale_research_cycle"),
        CheckConstraint("ingested_at >= observed_at", name="sale_research_clock"),
    )
