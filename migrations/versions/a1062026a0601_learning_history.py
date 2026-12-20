"""Append-only learning artifacts; source history and projections unchanged."""

import sqlalchemy as sa
from alembic import op

revision = "a1062026a0601"
down_revision = "72552026a0501"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "learning_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("collection_id", sa.String(128), sa.ForeignKey("collections.id")),
        sa.Column("currency", sa.String(8)),
        sa.Column("horizon_seconds", sa.Integer()),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("target_at", sa.DateTime(timezone=True)),
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("learning_artifacts.id")),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('model', 'forecast', 'evaluation', 'worker')", name="learning_kind"
        ),
        sa.CheckConstraint("recorded_at >= as_of", name="learning_recording_clock"),
        sa.UniqueConstraint("kind", "parent_id", name="uq_learning_parent_kind"),
    )
    op.create_index(
        "ix_learning_scope",
        "learning_artifacts",
        ["kind", "collection_id", "currency", "horizon_seconds", "recorded_at"],
    )
    op.create_index("ix_learning_due", "learning_artifacts", ["kind", "target_at"])
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON learning_artifacts "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
    )


def downgrade():
    op.drop_table("learning_artifacts")
