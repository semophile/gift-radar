"""Index the exact official-URL/knowledge-clock predicate used by sales coverage."""

from alembic import op
from sqlalchemy import text

revision = "f1162026a0201"
down_revision = "f1162026a0101"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_listing_official_identity_clock",
            "listing_snapshots",
            ["listing_id", "observed_at", "ingested_at"],
            postgresql_where=text(
                r"listing_url ~ '^https://t\.me/nft/[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*$'"
            ),
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_listing_official_identity_clock",
            table_name="listing_snapshots",
            postgresql_concurrently=True,
        )
