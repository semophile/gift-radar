"""Immutable flip decisions and reusable visual assets, separate from quotes."""

from uuid import UUID

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base, History


class FlipArtifact(Base, History):
    __tablename__ = "flip_artifacts"
    kind: Mapped[str] = mapped_column(String(32))
    gift_id: Mapped[UUID | None] = mapped_column(ForeignKey("gifts.id"))
    collection_id: Mapped[str | None] = mapped_column(ForeignKey("collections.id"))
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("flip_artifacts.id"))
    version: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        CheckConstraint("ingested_at >= observed_at", name="flip_knowledge_clock"),
        CheckConstraint(
            "kind IN ('decision','outcome','cycle','visual_asset','visual_descriptor')",
            name="flip_kind",
        ),
        Index("ix_flip_kind_clock", "kind", "observed_at", "ingested_at", "id"),
        Index("ix_flip_gift_clock", "gift_id", "kind", "observed_at", "ingested_at"),
        Index("ix_flip_parent", "parent_id", "kind"),
    )
