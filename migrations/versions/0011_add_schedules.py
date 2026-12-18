"""Persist one UTC timer per workflow and admit scheduled trigger receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

SOURCES = (
    "(kind = 'manual' AND actor_id IS NOT NULL AND event_type IS NULL) OR "
    "(kind = 'webhook' AND actor_id IS NULL AND event_type IS NOT NULL)"
)


def upgrade() -> None:
    op.create_table(
        "schedules",
        sa.Column("organization_id", sa.Uuid(), primary_key=True),
        sa.Column("workflow_id", sa.Uuid(), primary_key=True),
        sa.Column("workflow_version", sa.Integer(), nullable=False),
        sa.Column("next_due_at", sa.DateTime(timezone=True)),
        sa.Column("last_due_at", sa.DateTime(timezone=True)),
        sa.Column("last_decision", sa.String()),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_schedule_version",
        ),
        sa.CheckConstraint(
            "(last_due_at IS NULL) = (last_decision IS NULL) AND "
            "last_decision IN ('dispatched', 'coalesced', 'missed', 'overlap')",
            name="ck_schedule_decision",
        ),
    )
    op.create_index(
        "ix_schedule_due",
        "schedules",
        ["next_due_at", "organization_id", "workflow_id"],
    )
    op.create_index(
        "ix_execution_unfinished",
        "executions",
        ["organization_id", "workflow_id"],
        postgresql_where=sa.text(
            "status IN ('pending', 'running', 'retry_wait', 'outcome_unknown')"
        ),
    )
    op.drop_constraint("ck_trigger_source", "trigger_events", type_="check")
    op.create_check_constraint(
        "ck_trigger_source",
        "trigger_events",
        SOURCES + " OR (kind = 'schedule' AND actor_id IS NULL AND event_type IS NULL)",
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM schedules)
                OR EXISTS (SELECT 1 FROM trigger_events WHERE kind = 'schedule')
                OR EXISTS (SELECT 1 FROM workflow_versions
                           WHERE definition->'trigger'->>'type' = 'schedule')
                OR EXISTS (SELECT 1 FROM workflows
                           WHERE draft->'trigger'->>'type' = 'schedule') THEN
                RAISE EXCEPTION 'Cannot discard schedules or scheduled history';
            END IF;
        END $$
    """)
    op.drop_constraint("ck_trigger_source", "trigger_events", type_="check")
    op.create_check_constraint("ck_trigger_source", "trigger_events", SOURCES)
    op.drop_index("ix_execution_unfinished", table_name="executions")
    op.drop_table("schedules")
