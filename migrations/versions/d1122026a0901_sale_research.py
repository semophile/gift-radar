"""Dedicated immutable DB-only shadow sales research artifacts."""

import sqlalchemy as sa
from alembic import op

revision = "d1122026a0901"
down_revision = "c1122026a0801"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sale_research_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scope", sa.String(160), nullable=False),
        sa.Column("bucket", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("scope", "bucket", name="uq_sale_research_cycle"),
        sa.CheckConstraint("ingested_at >= observed_at", name="sale_research_clock"),
    )
    for clock in ("observed_at", "ingested_at"):
        op.create_index(f"ix_sale_research_artifacts_{clock}", "sale_research_artifacts", [clock])
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON sale_research_artifacts "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
    )


def downgrade():
    op.drop_table("sale_research_artifacts")
