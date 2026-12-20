"""Read pending forecast IDs and clocks without scanning wide forecast rows."""

from alembic import op

revision = "f1182026a0301"
down_revision = "f1182026a0201"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_learning_pending_clock",
            "learning_artifacts",
            ["kind", "target_at", "id"],
            postgresql_include=["recorded_at"],
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_learning_pending_clock",
            table_name="learning_artifacts",
            postgresql_concurrently=True,
        )
