"""Bound latest source clocks and chronological learning reads."""

from alembic import op

revision = "f1132026a0401"
down_revision = "f1132026a0301"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_listing_observation_clock",
            "listing_snapshots",
            ["observed_at", "ingested_at", "listing_id"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_learning_kind_recorded",
            "learning_artifacts",
            ["kind", "recorded_at", "id"],
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_learning_kind_recorded",
            table_name="learning_artifacts",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "ix_listing_observation_clock",
            table_name="listing_snapshots",
            postgresql_concurrently=True,
        )
