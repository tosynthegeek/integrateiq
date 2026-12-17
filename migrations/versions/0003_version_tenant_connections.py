"""version tenant connections

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17 11:17:01.460523

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "connections",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.CheckConstraint("revision > 0", name="ck_connection_revision"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
    )
    op.create_table(
        "connection_versions",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "connection_id"],
            ["connections.organization_id", "connections.id"],
            name="fk_connection_version_owner",
        ),
        sa.PrimaryKeyConstraint("organization_id", "connection_id", "revision"),
    )
    op.execute("""
        CREATE FUNCTION reject_connection_revision_change()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Connection revisions are immutable';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER preserve_connection_versions
        BEFORE UPDATE OR DELETE OR TRUNCATE ON connection_versions
        FOR EACH STATEMENT EXECUTE FUNCTION reject_connection_revision_change()
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("connection_versions")
    op.drop_table("connections")
    op.execute("DROP FUNCTION reject_connection_revision_change()")
