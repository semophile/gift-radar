"""Add provider estimates and last-sale claims, preserving all source history."""

import sqlalchemy as sa
from alembic import op

revision = "b1122026a0701"
down_revision = "a1062026a0601"
branch_labels = None
depends_on = None


def history_columns():
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
    )


def upgrade():
    op.create_table(
        "value_info_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempted", sa.Integer(), nullable=False),
        sa.Column("saved", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(64)),
    )
    op.create_index("ix_value_info_runs_started", "value_info_runs", ["started_at"])
    op.create_table(
        "provider_reported_last_sales",
        *history_columns(),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id"), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("price_minor", sa.BigInteger(), nullable=False),
        sa.Column("venue", sa.String(32), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.UniqueConstraint(
            "gift_id", "source", "occurred_at", "venue", name="uq_provider_last_sale_event"
        ),
        sa.CheckConstraint("price_minor >= 0", name="provider_sale_nonnegative"),
        sa.CheckConstraint("ingested_at >= observed_at", name="provider_sale_recording_clock"),
        sa.CheckConstraint("occurred_at <= observed_at", name="provider_sale_event_clock"),
    )
    op.create_table(
        "provider_value_snapshots",
        *history_columns(),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id"), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("value_info_runs.id"), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("estimates", sa.JSON(), nullable=False),
        sa.Column("reported_sale_id", sa.Uuid(), sa.ForeignKey("provider_reported_last_sales.id")),
        sa.Column("reported_sale_quote_minor", sa.BigInteger()),
        sa.Column("quality", sa.JSON(), nullable=False),
        sa.UniqueConstraint("gift_id", "source", "observed_at", name="uq_provider_value_poll"),
        sa.CheckConstraint("ingested_at >= observed_at", name="provider_value_recording_clock"),
    )
    for table, prefix in (
        ("provider_value_snapshots", "provider_value"),
        ("provider_reported_last_sales", "provider_sale"),
    ):
        for clock in ("observed_at", "ingested_at"):
            op.create_index(f"ix_{table}_{clock}", table, [clock])
        op.create_index(f"ix_{prefix}_asof", table, ["gift_id", "observed_at", "ingested_at"])
        op.execute(
            f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
        )


def downgrade():
    for table in ("provider_value_snapshots", "provider_reported_last_sales", "value_info_runs"):
        op.drop_table(table)
