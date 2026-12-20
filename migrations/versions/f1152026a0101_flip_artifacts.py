"""Reusable visual assets and immutable prospective flip research."""

import sqlalchemy as sa
from alembic import op

revision = "f1152026a0101"
down_revision = "f1132026a0401"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout='3s'")
    op.create_table(
        "flip_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("gift_id", sa.Uuid(), sa.ForeignKey("gifts.id")),
        sa.Column("collection_id", sa.String(128), sa.ForeignKey("collections.id")),
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("flip_artifacts.id")),
        sa.Column("version", sa.String(128), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.CheckConstraint("ingested_at >= observed_at", name="flip_knowledge_clock"),
        sa.CheckConstraint(
            "kind IN ('decision','outcome','cycle','visual_asset','visual_descriptor')",
            name="flip_kind",
        ),
    )
    for name, columns in (
        ("ix_flip_kind_clock", ["kind", "observed_at", "ingested_at", "id"]),
        ("ix_flip_gift_clock", ["gift_id", "kind", "observed_at", "ingested_at"]),
        ("ix_flip_parent", ["parent_id", "kind"]),
        ("ix_flip_artifacts_observed_at", ["observed_at"]),
        ("ix_flip_artifacts_ingested_at", ["ingested_at"]),
    ):
        op.create_index(name, "flip_artifacts", columns)
    op.execute(
        "CREATE TRIGGER flip_append_only BEFORE UPDATE OR DELETE ON flip_artifacts "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
    )


def downgrade():
    op.drop_table("flip_artifacts")
