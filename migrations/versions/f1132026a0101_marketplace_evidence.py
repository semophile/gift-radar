"""Immutable marketplace evidence and restart-safe cursor projections."""

import sqlalchemy as sa
from alembic import op

revision = "f1132026a0101"
down_revision = "e1122026a1001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "marketplace_evidence",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("record_key", sa.String(160), nullable=False),
        sa.Column("source_asset_id", sa.String(128)),
        sa.Column("source_collection_id", sa.String(128)),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id")),
        sa.Column("collection_id", sa.String(128), sa.ForeignKey("collections.id")),
        sa.Column("event_at", sa.DateTime(timezone=True)),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("source", "kind", "record_key"),
        sa.CheckConstraint(
            "ingested_at >= observed_at", name="marketplace_evidence_knowledge_clock"
        ),
        sa.CheckConstraint(
            "event_at IS NULL OR event_at <= observed_at", name="marketplace_evidence_event_clock"
        ),
    )
    for field in (
        "source",
        "kind",
        "source_asset_id",
        "source_collection_id",
        "gift_id",
        "collection_id",
        "event_at",
        "observed_at",
        "ingested_at",
    ):
        op.create_index("ix_marketplace_evidence_" + field, "marketplace_evidence", [field])
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON marketplace_evidence "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
    )
    op.create_table(
        "marketplace_checkpoints",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("scope", sa.String(128), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("marketplace_checkpoints")
    op.drop_table("marketplace_evidence")
