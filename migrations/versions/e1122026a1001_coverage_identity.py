"""Durable watcher projection, immutable selection history and canonical evidence."""

import sqlalchemy as sa
from alembic import op

revision = "e1122026a1001"
down_revision = "d1122026a0901"
branch_labels = None
depends_on = None


def history():
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
    )


def upgrade():
    op.create_table(
        "value_watch_states",
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id"), primary_key=True),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_priority", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
    )
    for field in ("next_due_at", "current_priority"):
        op.create_index("ix_value_watch_states_" + field, "value_watch_states", [field])
    op.create_table(
        "value_watch_state_events",
        *history(),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id"), nullable=False),
        sa.Column("event_key", sa.String(160), nullable=False, unique=True),
        sa.Column("details", sa.JSON(), nullable=False),
    )
    op.create_index("ix_value_watch_state_events_gift_id", "value_watch_state_events", ["gift_id"])
    op.create_table(
        "identity_evidence",
        *history(),
        sa.Column("canonical_gift_id", sa.Uuid(), sa.ForeignKey("gifts.id")),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("currency", sa.String(8)),
        sa.Column("source_listing_id", sa.String(256)),
        sa.Column("source_gift_id", sa.String(256), nullable=False),
        sa.Column("source_url", sa.String(512)),
        sa.Column("origin_id", sa.String(256), nullable=False),
        sa.Column("identity_version", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("conflict_reason", sa.String(128)),
        sa.Column("identity_evidence", sa.JSON(), nullable=False),
        sa.UniqueConstraint(
            "source",
            "source_gift_id",
            "origin_id",
            "identity_version",
            name="uq_identity_origin_version",
        ),
        sa.CheckConstraint("ingested_at >= observed_at", name="identity_knowledge_clock"),
        sa.CheckConstraint(
            "status IN ('CANONICAL_CONFIRMED','CANONICAL_PROBABLE',"
            "'CANONICAL_CONFLICT','UNRESOLVED')",
            name="identity_status",
        ),
    )
    op.create_index(
        "ix_identity_canonical_asof",
        "identity_evidence",
        ["canonical_gift_id", "observed_at", "ingested_at"],
    )
    op.create_index(
        "ix_identity_source_asof",
        "identity_evidence",
        ["source", "source_gift_id", "observed_at", "ingested_at"],
    )
    for table in ("identity_evidence", "value_watch_state_events"):
        for clock in ("observed_at", "ingested_at"):
            op.create_index(f"ix_{table}_{clock}", table, [clock])
        op.execute(
            f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
        )


def downgrade():
    op.drop_table("identity_evidence")
    op.drop_table("value_watch_state_events")
    op.drop_table("value_watch_states")
