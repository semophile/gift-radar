"""Maintain visibility maps before append-only tables lose index-only performance."""

from alembic import op

revision = "f1182026a0201"
down_revision = "f1182026a0101"
branch_labels = None
depends_on = None


def upgrade():
    # Fail rather than queue a long metadata lock in front of live ingestion.
    op.execute("SET LOCAL lock_timeout = '2000ms'")
    for table in ("marketplace_evidence", "listing_snapshots"):
        op.execute(
            f"ALTER TABLE {table} SET ("
            "autovacuum_vacuum_insert_threshold = 1000, "
            "autovacuum_vacuum_insert_scale_factor = 0.005)"
        )


def downgrade():
    op.execute("SET LOCAL lock_timeout = '2000ms'")
    for table in ("marketplace_evidence", "listing_snapshots"):
        op.execute(
            f"ALTER TABLE {table} RESET (autovacuum_vacuum_insert_threshold, "
            "autovacuum_vacuum_insert_scale_factor)"
        )
