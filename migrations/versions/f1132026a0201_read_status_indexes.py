"""Online indexes for bounded status readers; retained history is untouched."""

import sqlalchemy as sa
from alembic import op

revision = "f1132026a0201"
down_revision = "f1132026a0101"
branch_labels = None
depends_on = None


def upgrade():
    # CONCURRENTLY keeps normal collector inserts available during the build.
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_identity_subject_latest",
            "identity_evidence",
            [
                "source",
                "source_gift_id",
                "source_listing_id",
                "currency",
                sa.text("observed_at DESC"),
                sa.text("ingested_at DESC"),
                sa.text("id DESC"),
            ],
            postgresql_include=["status", "canonical_gift_id"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_listing_missing_asof",
            "listing_snapshots",
            ["listing_id", "observed_at", "ingested_at"],
            postgresql_where=sa.text("status = 'missing_unconfirmed'"),
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_listing_missing_asof", table_name="listing_snapshots", postgresql_concurrently=True
        )
        op.drop_index(
            "ix_identity_subject_latest",
            table_name="identity_evidence",
            postgresql_concurrently=True,
        )
