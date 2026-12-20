"""Immutable paper/backtest artifacts and explicitly unknown real fees."""

import sqlalchemy as sa
from alembic import op

revision = "41f42026a0401"
down_revision = "5f72026a0201"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("paper_trades", "fees", existing_type=sa.Numeric(38, 9), nullable=True)
    op.create_table(
        "simulation_artifacts",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("strategy_runs.id"), primary_key=True),
        sa.Column("collection_id", sa.String(128), sa.ForeignKey("collections.id"), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    for column in ("collection_id", "end", "created_at"):
        op.create_index(f"ix_simulation_artifacts_{column}", "simulation_artifacts", [column])
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON simulation_artifacts "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
    )


def downgrade():
    # Unknown fees must never be silently replaced with zero to fit the older schema.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM paper_trades WHERE fees IS NULL) THEN "
        "RAISE EXCEPTION 'Cannot downgrade while unknown simulated fees exist'; "
        "END IF; END $$;"
    )
    op.drop_table("simulation_artifacts")
    op.alter_column("paper_trades", "fees", existing_type=sa.Numeric(38, 9), nullable=False)
