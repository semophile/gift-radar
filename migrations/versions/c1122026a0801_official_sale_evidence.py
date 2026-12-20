"""Append-only official transitions, pseudonymous owner evidence and RPC budget."""

import sqlalchemy as sa
from alembic import op

revision = "c1122026a0801"
down_revision = "b1122026a0701"
branch_labels = None
depends_on = None


def clocks():
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
    )


def upgrade():
    op.create_table(
        "official_sale_evidence",
        *clocks(),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id"), nullable=False),
        sa.Column("event_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("price_minor", sa.BigInteger(), nullable=False),
        sa.Column("venue", sa.String(32), nullable=False),
        sa.Column(
            "baseline_snapshot_id",
            sa.Uuid(),
            sa.ForeignKey("provider_value_snapshots.id"),
            nullable=False,
        ),
        sa.Column(
            "provider_snapshot_id",
            sa.Uuid(),
            sa.ForeignKey("provider_value_snapshots.id"),
            nullable=False,
        ),
        sa.Column("classification", sa.String(64), nullable=False),
        sa.Column("native_execution_price", sa.Numeric(38, 9)),
        sa.Column("native_execution_currency", sa.String(8)),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.UniqueConstraint("gift_id", "event_at", "venue", name="uq_official_sale_transition"),
        sa.CheckConstraint("ingested_at >= observed_at", name="official_sale_knowledge_clock"),
        sa.CheckConstraint("event_at <= observed_at", name="official_sale_event_clock"),
        sa.CheckConstraint("price_minor >= 0", name="official_sale_nonnegative"),
    )
    op.create_table(
        "gift_owner_observations",
        *clocks(),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id"), nullable=False),
        sa.Column("telegram_slug", sa.String(256), nullable=False),
        sa.Column("telegram_gift_id", sa.String(64), nullable=False),
        sa.Column("collection_id", sa.String(128), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("owner_fingerprint", sa.String(64)),
        sa.Column("owner_changed", sa.Boolean(), nullable=False),
        sa.Column("attributes", sa.JSON(), nullable=False),
        sa.Column("native_asks", sa.JSON(), nullable=False),
        sa.Column("quality", sa.JSON(), nullable=False),
        sa.UniqueConstraint("gift_id", "observed_at", name="uq_owner_observation"),
        sa.CheckConstraint("ingested_at >= observed_at", name="owner_knowledge_clock"),
    )
    op.create_table(
        "value_info_attempts",
        *clocks(),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id"), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("value_info_runs.id"), nullable=False),
        sa.Column("method", sa.String(64), nullable=False),
        sa.CheckConstraint("ingested_at >= observed_at", name="value_attempt_clock"),
    )
    for table, prefix in (
        ("official_sale_evidence", "official_sale"),
        ("gift_owner_observations", "owner"),
    ):
        op.create_index(f"ix_{prefix}_asof", table, ["gift_id", "observed_at", "ingested_at"])
    op.create_index("ix_value_attempt_budget", "value_info_attempts", ["observed_at", "run_id"])
    op.create_index("ix_value_attempt_gift", "value_info_attempts", ["gift_id", "observed_at"])
    for table in ("official_sale_evidence", "gift_owner_observations", "value_info_attempts"):
        for clock in ("observed_at", "ingested_at"):
            op.create_index(f"ix_{table}_{clock}", table, [clock])
        op.execute(
            f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
        )


def downgrade():
    for table in ("value_info_attempts", "gift_owner_observations", "official_sale_evidence"):
        op.drop_table(table)
