"""Cover evidence counters and latest watcher event selection without wide scans."""

from alembic import op
from sqlalchemy import text

revision = "f1182026a0101"
down_revision = "f1162026a0201"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_marketplace_evidence_status_clock",
            "marketplace_evidence",
            ["source", "kind", "observed_at", "ingested_at"],
            postgresql_include=["gift_id"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_watch_event_latest_clock",
            "value_watch_state_events",
            ["gift_id", text("observed_at DESC"), text("ingested_at DESC"), text("id DESC")],
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_watch_event_latest_clock",
            table_name="value_watch_state_events",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "ix_marketplace_evidence_status_clock",
            table_name="marketplace_evidence",
            postgresql_concurrently=True,
        )
