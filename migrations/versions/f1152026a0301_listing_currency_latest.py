"""Cover exact per-listing/currency as-of seeks without scanning the other currency."""

from alembic import op
from sqlalchemy import text

revision = "f1152026a0301"
down_revision = "f1152026a0201"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_listing_currency_latest",
            "listing_snapshots",
            ["listing_id", "currency", text("observed_at DESC"), text("ingested_at DESC")],
            postgresql_include=["id", "price", "status", "run_id"],
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_listing_currency_latest",
            table_name="listing_snapshots",
            postgresql_concurrently=True,
        )
