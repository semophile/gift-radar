"""Verified market mappings and per-observation provenance/quality."""

import sqlalchemy as sa
from alembic import op

revision = "5f72026a0201"
down_revision = "29d132ae8f01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "collection_aliases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(64), sa.ForeignKey("marketplaces.id"), nullable=False),
        sa.Column("source_collection_id", sa.String(128), nullable=False),
        sa.Column("collection_id", sa.String(128), sa.ForeignKey("collections.id"), nullable=False),
        sa.Column("mapping_evidence", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source", "source_collection_id"),
    )
    op.add_column(
        "gifts",
        sa.Column(
            "collection_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )
    op.execute(
        "UPDATE gifts SET collection_verified=true "
        "WHERE telegram_slug IS NOT NULL OR telegram_gift_id IS NOT NULL"
    )
    op.create_index(
        "uq_verified_collection_number",
        "gifts",
        ["collection_id", "number"],
        unique=True,
        postgresql_where=sa.text("collection_verified"),
    )
    op.add_column(
        "listing_snapshots", sa.Column("provenance", sa.JSON(), nullable=False, server_default="{}")
    )
    op.add_column(
        "collection_snapshots", sa.Column("quality", sa.JSON(), nullable=False, server_default="{}")
    )
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON collection_aliases "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
    )


def downgrade():
    op.drop_column("collection_snapshots", "quality")
    op.drop_column("listing_snapshots", "provenance")
    op.drop_index("uq_verified_collection_number", table_name="gifts")
    op.drop_column("gifts", "collection_verified")
    op.drop_table("collection_aliases")
