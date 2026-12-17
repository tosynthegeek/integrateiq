"""record execution steps and attempts

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17 16:22:14.557813

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "step_executions",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("output", sa.JSON(none_as_null=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'retry_wait', 'interrupted', "
            "'succeeded', 'failed', 'skipped', 'outcome_unknown')",
            name="ck_step_status",
        ),
        sa.CheckConstraint(
            "position > 0 AND attempt_count >= 0", name="ck_step_counts"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_step_execution",
        ),
        sa.PrimaryKeyConstraint("organization_id", "execution_id", "step_id"),
        sa.UniqueConstraint(
            "organization_id", "execution_id", "position", name="uq_step_position"
        ),
    )
    op.create_table(
        "step_attempts",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.String(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("fencing_token", sa.Integer(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'interrupted') AND "
            "(status = 'running') = (finished_at IS NULL)",
            name="ck_attempt_status",
        ),
        sa.CheckConstraint(
            "number > 0 AND fencing_token > 0", name="ck_attempt_counts"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "execution_id", "step_id"],
            [
                "step_executions.organization_id",
                "step_executions.execution_id",
                "step_executions.step_id",
            ],
            name="fk_attempt_step",
        ),
        sa.PrimaryKeyConstraint("organization_id", "execution_id", "step_id", "number"),
    )
    op.create_index(
        "ix_execution_history",
        "executions",
        ["organization_id", "created_at", "id"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_execution_history", table_name="executions")
    op.drop_table("step_attempts")
    op.drop_table("step_executions")
