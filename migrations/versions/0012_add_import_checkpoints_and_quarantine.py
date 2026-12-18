"""Add guarded import checkpoints, batch attempts and quarantine evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_attempt_kind", "step_attempts", type_="check")
    op.create_check_constraint(
        "ck_attempt_kind",
        "step_attempts",
        "kind IN ('read','batch','write','verify','reuse') AND "
        "(kind IN ('read','batch')) = (operation_key IS NULL)",
    )
    op.create_table(
        "checkpoints",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("partition", sa.String(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("watermark", sa.BigInteger(), nullable=False),
        sa.Column("after_time", sa.BigInteger(), nullable=True),
        sa.Column("after_key", sa.String(), nullable=True),
        sa.Column("snapshot", sa.BigInteger(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "revision > 0 AND watermark >= 0 AND "
            "(snapshot IS NULL) = (after_key IS NULL) AND "
            "(after_time IS NULL) = (after_key IS NULL)",
            name="ck_checkpoint_cursor",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id"],
            ["workflows.organization_id", "workflows.id"],
            name="fk_checkpoint_workflow",
        ),
        sa.PrimaryKeyConstraint(
            "organization_id", "workflow_id", "step_id", "source", "partition"
        ),
    )
    op.create_table(
        "quarantine",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("partition", sa.String(), nullable=False),
        sa.Column("source_time", sa.BigInteger(), nullable=False),
        sa.Column("source_key", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "step_id", "source", "partition"],
            [
                "checkpoints.organization_id",
                "checkpoints.workflow_id",
                "checkpoints.step_id",
                "checkpoints.source",
                "checkpoints.partition",
            ],
            name="fk_quarantine_checkpoint",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
        sa.UniqueConstraint(
            "organization_id",
            "workflow_id",
            "step_id",
            "source",
            "partition",
            "source_time",
            "source_key",
            name="uq_quarantine_row",
        ),
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM checkpoints)
               OR EXISTS (SELECT 1 FROM step_attempts WHERE kind='batch')
               OR EXISTS (
                   SELECT 1 FROM workflows,
                       json_array_elements(draft->'steps') AS step
                   WHERE step->'operation'->>'type' IN
                       ('customer_put', 'sync_customers', 'import_shipments')
               )
               OR EXISTS (
                   SELECT 1 FROM workflow_versions,
                       json_array_elements(definition->'steps') AS step
                   WHERE step->'operation'->>'type' IN
                       ('customer_put', 'sync_customers', 'import_shipments')
               ) THEN
                RAISE EXCEPTION 'Cannot discard import history';
            END IF;
        END $$
    """)
    op.drop_table("quarantine")
    op.drop_table("checkpoints")
    op.drop_constraint("ck_attempt_kind", "step_attempts", type_="check")
    op.create_check_constraint(
        "ck_attempt_kind",
        "step_attempts",
        "kind IN ('read','write','verify','reuse') AND "
        "(kind = 'read') = (operation_key IS NULL)",
    )
