"""accept workflow submissions

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17 11:55:46.606191

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "trigger_events",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("trigger_id", sa.Uuid(), nullable=False),
        sa.Column("event_key", sa.String(), nullable=False),
        sa.Column("event_type", sa.String(), nullable=True),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("correlation_id", sa.Uuid(), nullable=False),
        sa.Column("input_hash", sa.LargeBinary(), nullable=False),
        sa.Column("input_size", sa.Integer(), nullable=False),
        sa.Column("input_bytes", sa.LargeBinary(), nullable=True),
        sa.Column("object_id", sa.Uuid(), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(kind = 'manual' AND actor_id IS NOT NULL AND event_type IS NULL) OR "
            "(kind = 'webhook' AND actor_id IS NULL AND event_type IS NOT NULL)",
            name="ck_trigger_source",
        ),
        sa.CheckConstraint(
            "(input_bytes IS NULL) <> (object_id IS NULL) "
            "AND input_size > 0 AND octet_length(input_hash) = 32 "
            "AND (input_bytes IS NULL OR octet_length(input_bytes) = input_size)",
            name="ck_trigger_input",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "actor_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_trigger_actor",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
        sa.UniqueConstraint(
            "organization_id",
            "kind",
            "trigger_id",
            "event_key",
            name="uq_trigger_receipt",
        ),
    )
    op.create_table(
        "executions",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trigger_event_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('pending')", name="ck_execution_status"),
        sa.CheckConstraint("generation > 0", name="ck_execution_generation"),
        sa.ForeignKeyConstraint(
            ["organization_id", "trigger_event_id"],
            ["trigger_events.organization_id", "trigger_events.id"],
            name="fk_execution_receipt",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_execution_version",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
        sa.UniqueConstraint(
            "organization_id", "trigger_event_id", name="uq_execution_receipt"
        ),
    )
    op.create_table(
        "outbox",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("message_type", sa.String(), nullable=False),
        sa.Column(
            "due_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.CheckConstraint("generation > 0 AND attempts >= 0", name="ck_outbox_counts"),
        sa.ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_outbox_execution",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
        sa.UniqueConstraint(
            "organization_id",
            "execution_id",
            "generation",
            "message_type",
            name="uq_outbox_dispatch",
        ),
    )
    op.create_index(
        "ix_outbox_due",
        "outbox",
        ["due_at", "id"],
        unique=False,
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "ix_outbox_due",
        table_name="outbox",
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.drop_table("outbox")
    op.drop_table("executions")
    op.drop_table("trigger_events")
