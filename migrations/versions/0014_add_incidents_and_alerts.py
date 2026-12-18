"""Add incident history, alert policies and execution timing."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "incident_policies",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("threshold", sa.Integer(), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "threshold BETWEEN 1 AND 10000 "
            "AND window_seconds BETWEEN 1 AND 86400 "
            "AND cooldown_seconds BETWEEN 1 AND 604800",
            name="ck_incident_policy",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("organization_id"),
    )
    op.create_table(
        "incidents",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_version", sa.Integer(), nullable=False),
        sa.Column("step_id", sa.String(), nullable=True),
        sa.Column("connector", sa.String(), nullable=True),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("code", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_alert_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('open','acknowledged','resolved') "
            "AND category IN ('failure','outcome_unknown','reconciliation') "
            "AND occurrence_count >= 0 AND revision >= 0",
            name="ck_incident_state",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_incident_version",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
        sa.UniqueConstraint(
            "organization_id",
            "workflow_id",
            "workflow_version",
            "step_id",
            "connector",
            "category",
            "code",
            name="uq_incident_signature",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_incident_history",
        "incidents",
        ["organization_id", "last_seen_at", "id"],
        unique=False,
    )
    op.create_table(
        "incident_occurrences",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=True),
        sa.Column("generation", sa.Integer(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("finding_number", sa.Integer(), nullable=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(execution_id IS NULL) <> (run_id IS NULL) "
            "AND (generation IS NULL) = (execution_id IS NULL) "
            "AND (finding_number IS NULL) = (run_id IS NULL) "
            "AND generation > 0",
            name="ck_occurrence_source",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_occurrence_execution",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            name="fk_occurrence_incident",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "finding_number"],
            [
                "reconciliation_findings.organization_id",
                "reconciliation_findings.run_id",
                "reconciliation_findings.number",
            ],
            name="fk_occurrence_finding",
        ),
        sa.PrimaryKeyConstraint("organization_id", "incident_id", "number"),
        sa.UniqueConstraint(
            "organization_id",
            "execution_id",
            "generation",
            name="uq_execution_occurrence",
        ),
        sa.UniqueConstraint(
            "organization_id", "run_id", "finding_number", name="uq_finding_occurrence"
        ),
    )
    op.create_index(
        "ix_occurrence_window",
        "incident_occurrences",
        ["organization_id", "incident_id", "seen_at"],
        unique=False,
    )
    op.create_table(
        "incident_alerts",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("threshold", sa.Integer(), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id", "number"],
            [
                "incident_occurrences.organization_id",
                "incident_occurrences.incident_id",
                "incident_occurrences.number",
            ],
            name="fk_alert_occurrence",
        ),
        sa.PrimaryKeyConstraint("organization_id", "incident_id", "number"),
    )
    op.create_index(
        "ix_incident_alerts",
        "incident_alerts",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.add_column(
        "executions",
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("step_attempts", sa.Column("connector", sa.String(), nullable=True))
    op.create_index(
        "ix_attempt_time",
        "step_attempts",
        ["organization_id", "started_at"],
        unique=False,
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM incidents) "
            "OR EXISTS (SELECT FROM incident_policies)"
        )
    ):
        raise RuntimeError("Archive incident history and policies before downgrade")
    op.drop_index("ix_attempt_time", table_name="step_attempts")
    op.drop_column("step_attempts", "connector")
    op.drop_column("executions", "finished_at")
    op.drop_index("ix_incident_alerts", table_name="incident_alerts")
    op.drop_table("incident_alerts")
    op.drop_index("ix_occurrence_window", table_name="incident_occurrences")
    op.drop_table("incident_occurrences")
    op.drop_index("ix_incident_history", table_name="incidents")
    op.drop_table("incidents")
    op.drop_table("incident_policies")
