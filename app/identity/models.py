"""Append-only identity decisions with immutable source-observation provenance."""

from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base, History


class IdentityEvidence(Base, History):
    __tablename__ = "identity_evidence"
    canonical_gift_id: Mapped[UUID | None] = mapped_column(ForeignKey("gifts.id"))
    source: Mapped[str] = mapped_column(String(64))
    currency: Mapped[str | None] = mapped_column(String(8))
    source_listing_id: Mapped[str | None] = mapped_column(String(256))
    source_gift_id: Mapped[str] = mapped_column(String(256))
    source_url: Mapped[str | None] = mapped_column(String(512))
    origin_id: Mapped[str] = mapped_column(String(256))
    identity_version: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    conflict_reason: Mapped[str | None] = mapped_column(String(128))
    identity_evidence: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint(
            "source",
            "source_gift_id",
            "origin_id",
            "identity_version",
            name="uq_identity_origin_version",
        ),
        CheckConstraint("ingested_at >= observed_at", name="identity_knowledge_clock"),
        CheckConstraint(
            "status IN ('CANONICAL_CONFIRMED', 'CANONICAL_PROBABLE', "
            "'CANONICAL_CONFLICT', 'UNRESOLVED')",
            name="identity_status",
        ),
        Index("ix_identity_canonical_asof", "canonical_gift_id", "observed_at", "ingested_at"),
        Index("ix_identity_source_asof", "source", "source_gift_id", "observed_at", "ingested_at"),
        Index(
            "ix_identity_subject_latest",
            "source",
            "source_gift_id",
            "source_listing_id",
            "currency",
            text("observed_at DESC"),
            text("ingested_at DESC"),
            text("id DESC"),
            postgresql_include=["status", "canonical_gift_id"],
        ),
    )


class IdentityHead(Base):
    """Rebuildable latest-subject projection; source history remains immutable."""

    __tablename__ = "identity_heads"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = mapped_column(String(64))
    source_gift_id: Mapped[str] = mapped_column(String(256))
    source_listing_id: Mapped[str | None] = mapped_column(String(256))
    currency: Mapped[str | None] = mapped_column(String(8))
    evidence_id: Mapped[UUID] = mapped_column(ForeignKey("identity_evidence.id"))
    canonical_gift_id: Mapped[UUID | None] = mapped_column(ForeignKey("gifts.id"))
    status: Mapped[str] = mapped_column(String(32))
    observed_at = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "source",
            "source_gift_id",
            "source_listing_id",
            "currency",
            name="uq_identity_head_subject",
            postgresql_nulls_not_distinct=True,
        ),
    )
