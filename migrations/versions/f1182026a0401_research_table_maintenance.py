"""Keep narrow forecast/watcher index reads independent of growing JSON history."""

from alembic import op

revision = "f1182026a0401"
down_revision = "f1182026a0301"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '2000ms'")
    for table in ("learning_artifacts", "value_watch_state_events"):
        op.execute(
            f"ALTER TABLE {table} SET (autovacuum_vacuum_insert_threshold = 1000, "
            "autovacuum_vacuum_insert_scale_factor = 0.005)"
        )


def downgrade():
    op.execute("SET LOCAL lock_timeout = '2000ms'")
    for table in ("learning_artifacts", "value_watch_state_events"):
        op.execute(
            f"ALTER TABLE {table} RESET (autovacuum_vacuum_insert_threshold, "
            "autovacuum_vacuum_insert_scale_factor)"
        )
