"""Cover the measured hourly-growth read without fetching wide snapshot rows."""

from alembic import op

revision = "f1132026a0301"
down_revision = "f1132026a0201"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_listing_growth_clock",
            "listing_snapshots",
            ["ingested_at", "observed_at", "listing_id"],
            postgresql_include=["currency"],
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_listing_growth_clock", table_name="listing_snapshots", postgresql_concurrently=True
        )
