"""Immutable research results and mutable collector heartbeat projections."""

import sqlalchemy as sa
from alembic import op

revision = "72552026a0501"
down_revision = "41f42026a0401"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "collector_states",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("interval_seconds", sa.Numeric(12, 3), nullable=False),
        sa.Column("error_code", sa.String(128), nullable=True),
    )
    op.create_table(
        "research_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("collection_id", sa.String(128), sa.ForeignKey("collections.id"), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("split", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    for name in ("collection_id", "end", "created_at"):
        op.create_index(f"ix_research_artifacts_{name}", "research_artifacts", [name])
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON research_artifacts "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
    )


def downgrade():
    op.drop_table("research_artifacts")
    op.drop_table("collector_states")
