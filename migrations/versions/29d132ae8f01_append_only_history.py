"""Protect historical observations from accidental UPDATE/DELETE."""

from alembic import op

revision = "29d132ae8f01"
down_revision = "6b8b336d93be"
branch_labels = None
depends_on = None

HISTORY = (
    "gift_attributes",
    "listing_snapshots",
    "sales",
    "offers",
    "collection_snapshots",
    "attribute_snapshots",
    "market_snapshots",
    "paper_orders",
    "paper_trades",
    "signals",
    "model_predictions",
    "strategy_runs",
    "system_events",
)


def upgrade():
    op.execute("""
        CREATE FUNCTION reject_history_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'Historical records are append-only';
        END;
        $$;
    """)
    for table in HISTORY:
        op.execute(
            f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_history_mutation()"
        )


def downgrade():
    for table in HISTORY:
        op.execute(f"DROP TRIGGER append_only ON {table}")
    op.execute("DROP FUNCTION reject_history_mutation()")
