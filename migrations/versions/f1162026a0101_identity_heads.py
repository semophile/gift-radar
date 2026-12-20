"""Rebuildable latest identity heads; append-only evidence is unchanged."""

from alembic import op

revision = "f1162026a0101"
down_revision = "f1152026a0301"
branch_labels = None
depends_on = None

UPSERT = """INSERT INTO identity_heads
 (source,source_gift_id,source_listing_id,currency,evidence_id,canonical_gift_id,
  status,observed_at,ingested_at)
{selection}
ON CONFLICT ON CONSTRAINT uq_identity_head_subject DO UPDATE SET
 evidence_id=EXCLUDED.evidence_id,canonical_gift_id=EXCLUDED.canonical_gift_id,
 status=EXCLUDED.status,observed_at=EXCLUDED.observed_at,ingested_at=EXCLUDED.ingested_at
WHERE (EXCLUDED.observed_at,EXCLUDED.ingested_at,EXCLUDED.evidence_id) >
      (identity_heads.observed_at,identity_heads.ingested_at,identity_heads.evidence_id)
"""


def upgrade():
    # Commit trigger installation before the potentially long backfill. Concurrent
    # inserts maintain heads; the backfill cannot overwrite a newer decision.
    with op.get_context().autocommit_block():
        op.execute("""CREATE TABLE identity_heads (
          id bigserial PRIMARY KEY,source varchar(64) NOT NULL,
          source_gift_id varchar(256) NOT NULL,source_listing_id varchar(256),currency varchar(8),
          evidence_id uuid NOT NULL REFERENCES identity_evidence(id),
          canonical_gift_id uuid REFERENCES gifts(id),status varchar(32) NOT NULL,
          observed_at timestamptz NOT NULL,ingested_at timestamptz NOT NULL,
          CONSTRAINT uq_identity_head_subject UNIQUE NULLS NOT DISTINCT
            (source,source_gift_id,source_listing_id,currency))""")
        statement = UPSERT.format(
            selection="""VALUES
          (NEW.source,NEW.source_gift_id,NEW.source_listing_id,NEW.currency,NEW.id,
           NEW.canonical_gift_id,NEW.status,NEW.observed_at,NEW.ingested_at)"""
        )
        op.execute(
            "CREATE FUNCTION maintain_identity_head() RETURNS trigger LANGUAGE plpgsql "
            "AS $$ BEGIN " + statement + "; RETURN NEW; END; $$"
        )
        op.execute(
            "CREATE TRIGGER identity_head_insert AFTER INSERT ON identity_evidence "
            "FOR EACH ROW EXECUTE FUNCTION maintain_identity_head()"
        )
        op.execute(
            UPSERT.format(
                selection="""SELECT DISTINCT ON
          (source,source_gift_id,source_listing_id,currency)
          source,source_gift_id,source_listing_id,currency,id,canonical_gift_id,
          status,observed_at,ingested_at FROM identity_evidence
          ORDER BY source,source_gift_id,source_listing_id,currency,
                   observed_at DESC,ingested_at DESC,id DESC"""
            )
        )
        op.execute("ANALYZE identity_heads")


def downgrade():
    op.execute("DROP TRIGGER identity_head_insert ON identity_evidence")
    op.execute("DROP FUNCTION maintain_identity_head()")
    op.drop_table("identity_heads")
