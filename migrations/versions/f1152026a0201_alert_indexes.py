"""Private alert outbox reuses existing tables; bounded eligible stream and queue."""

from alembic import op

revision = "f1152026a0201"
down_revision = "f1152026a0101"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY ix_flip_alert_eligible_stream ON flip_artifacts "
            "(ingested_at,id) WHERE kind='decision' AND "
            "payload->'opportunity'->>'decision' IN ('WATCH','STRONG_WATCH')"
        )
        op.execute(
            "CREATE UNIQUE INDEX CONCURRENTLY uq_flip_alert_handled_decision ON system_events "
            "((details->>'chat_ref'),(details->>'decision_id')) WHERE source='flip_alerts' "
            "AND kind IN ('flip_alert_intent','flip_alert_suppression') "
            "AND details->>'decision_id' IS NOT NULL"
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY ix_alert_scope_kind_clock ON system_events "
            "(kind,(details->>'chat_ref'),ingested_at,id) WHERE source='flip_alerts'"
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY ix_alert_due_queue ON marketplace_checkpoints "
            "(((state->>'next_epoch')::double precision),scope) WHERE source='flip_alerts' "
            "AND scope LIKE 'queue:%' AND state->>'phase' IN ('PENDING','RETRY','STARTED')"
        )


def downgrade():
    with op.get_context().autocommit_block():
        for name in (
            "ix_alert_due_queue",
            "ix_alert_scope_kind_clock",
            "uq_flip_alert_handled_decision",
            "ix_flip_alert_eligible_stream",
        ):
            op.execute("DROP INDEX CONCURRENTLY " + name)
