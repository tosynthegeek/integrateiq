"""Add versioned reconciliation rules, leased runs and discrepancy evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_attempt_reconciliation",
        "step_attempts",
        ["organization_id", "step_id", "operation_key", "finished_at"],
        postgresql_where=sa.text("operation_key IS NOT NULL"),
    )
    op.create_table(
        "reconciliation_rules",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_version", sa.Integer(), nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("current", sa.Boolean(), nullable=False),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "revision > 0 AND (current OR next_due_at IS NULL)",
            name="ck_reconciliation_revision",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_reconciliation_workflow",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id", "revision"),
    )
    op.create_index(
        "ix_reconciliation_due",
        "reconciliation_rules",
        ["next_due_at"],
        unique=False,
        postgresql_where=sa.text("next_due_at IS NOT NULL"),
    )
    op.create_index(
        "uq_current_rule",
        "reconciliation_rules",
        ["organization_id", "id"],
        unique=True,
        postgresql_where=sa.text("current"),
    )
    op.create_table(
        "reconciliation_runs",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column("request_key", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease", sa.Uuid(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("cursor", sa.JSON(), nullable=False),
        sa.Column("checked", sa.Integer(), nullable=False),
        sa.Column("discrepancies", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.CheckConstraint(
            "trigger IN ('manual','schedule') AND "
            "status IN ('pending','running','completed','failed') AND "
            "(status='running')=(lease IS NOT NULL) AND "
            "(status IN ('completed','failed'))=(finished_at IS NOT NULL) AND "
            "(status='failed')=(error_code IS NOT NULL) AND "
            "checked >= discrepancies AND "
            "discrepancies >= 0 AND attempts >= 0",
            name="ck_reconciliation_run",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "rule_id", "revision"],
            [
                "reconciliation_rules.organization_id",
                "reconciliation_rules.id",
                "reconciliation_rules.revision",
            ],
            name="fk_run_rule",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
        sa.UniqueConstraint(
            "organization_id",
            "rule_id",
            "trigger",
            "request_key",
            name="uq_reconciliation_request",
        ),
    )
    op.create_index(
        "ix_reconciliation_history",
        "reconciliation_runs",
        ["organization_id", "rule_id", "id"],
        unique=False,
    )
    op.create_index(
        "ix_reconciliation_ready",
        "reconciliation_runs",
        ["ready_at"],
        unique=False,
        postgresql_where=sa.text("finished_at IS NULL"),
    )
    op.create_index(
        "uq_reconciliation_active",
        "reconciliation_runs",
        ["organization_id", "rule_id"],
        unique=True,
        postgresql_where=sa.text("finished_at IS NULL"),
    )
    op.create_table(
        "reconciliation_findings",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("record_key", sa.String(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "number > 0 AND "
            "kind IN ('missing','duplicate','late','mismatch','unverifiable')",
            name="ck_finding_kind",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["reconciliation_runs.organization_id", "reconciliation_runs.id"],
            name="fk_finding_run",
        ),
        sa.PrimaryKeyConstraint("organization_id", "run_id", "number"),
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM reconciliation_rules) THEN
                RAISE EXCEPTION 'Cannot discard reconciliation rules or evidence';
            END IF;
        END $$
    """)
    op.drop_table("reconciliation_findings")
    op.drop_table("reconciliation_runs")
    op.drop_table("reconciliation_rules")
    op.drop_index("ix_attempt_reconciliation", table_name="step_attempts")
