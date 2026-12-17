"""add local delivery queue

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-17 13:38:15.952921

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "local_jobs",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("message_type", sa.String(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("delivery_count", sa.Integer(), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dead_letter_reason", sa.String(), nullable=True),
        sa.CheckConstraint(
            "dead_letter_reason IS NULL OR settled_at IS NOT NULL",
            name="ck_local_job_dead_letter",
        ),
        sa.CheckConstraint(
            "generation > 0 AND delivery_count >= 0", name="ck_local_job_counts"
        ),
        sa.CheckConstraint(
            "lease_token IS NULL OR (delivery_count > 0 AND settled_at IS NULL)",
            name="ck_local_job_lease",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_local_job_execution",
        ),
        sa.PrimaryKeyConstraint("organization_id", "message_id"),
    )
    op.create_index(
        "ix_local_jobs_available",
        "local_jobs",
        ["available_at", "message_id"],
        unique=False,
        postgresql_where=sa.text("settled_at IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "ix_local_jobs_available",
        table_name="local_jobs",
        postgresql_where=sa.text("settled_at IS NULL"),
    )
    op.drop_table("local_jobs")
