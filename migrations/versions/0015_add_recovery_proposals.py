"""Bind approved recovery to immutable incident evidence and workflow versions."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def _trigger(kinds: str) -> None:
    op.drop_constraint("ck_trigger_source", "trigger_events", type_="check")
    op.create_check_constraint(
        "ck_trigger_source",
        "trigger_events",
        f"(kind IN ({kinds}) AND actor_id IS NOT NULL AND event_type IS NULL) OR "
        "(kind = 'webhook' AND actor_id IS NULL AND event_type IS NOT NULL) OR "
        "(kind = 'schedule' AND actor_id IS NULL AND event_type IS NULL)",
    )


def upgrade() -> None:
    _trigger("'manual','repair'")
    op.create_table(
        "proposals",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("occurrence", sa.Integer(), nullable=False),
        sa.Column("incident_revision", sa.Integer(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("target_version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_by", sa.Uuid(), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("execution_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('correction','repair') AND "
            "revision BETWEEN 1 AND 3 AND "
            "(revision>=2)=(approved_by IS NOT NULL) AND "
            "(revision>=2)=(approved_at IS NOT NULL) AND "
            "(revision=3)=(applied_by IS NOT NULL) AND "
            "(revision=3)=(applied_at IS NOT NULL) AND "
            "(revision=3)=(execution_id IS NOT NULL)",
            name="ck_proposal_state",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "applied_by"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_proposal_applied_by",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "approved_by"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_proposal_approved_by",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_proposal_result",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id", "occurrence"],
            [
                "incident_occurrences.organization_id",
                "incident_occurrences.incident_id",
                "incident_occurrences.number",
            ],
            name="fk_proposal_evidence",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "requested_by"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_proposal_requested_by",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "target_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_proposal_target",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
        sa.UniqueConstraint(
            "organization_id",
            "incident_id",
            "occurrence",
            "incident_revision",
            "target_version",
            name="uq_proposal_plan",
        ),
    )
    op.create_index(
        "uq_applied_occurrence",
        "proposals",
        ["organization_id", "incident_id", "occurrence"],
        unique=True,
        postgresql_where=sa.text("execution_id IS NOT NULL"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM proposals)")):
        raise RuntimeError("Archive recovery proposals before downgrade")
    _trigger("'manual'")
    op.drop_index(
        "uq_applied_occurrence",
        table_name="proposals",
        postgresql_where=sa.text("execution_id IS NOT NULL"),
    )
    op.drop_table("proposals")
