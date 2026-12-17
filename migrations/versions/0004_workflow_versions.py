"""store workflow drafts and published versions

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17 11:44:31.193524

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "workflows",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("published_version", sa.Integer(), nullable=False),
        sa.Column("draft", sa.JSON(none_as_null=True), nullable=True),
        sa.CheckConstraint(
            "draft_revision >= 0 AND published_version >= 0 "
            "AND published_version <= draft_revision",
            name="ck_workflow_revisions",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
    )
    op.create_table(
        "workflow_versions",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "version > 0 AND draft_revision >= version", name="ck_workflow_version"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id"],
            ["workflows.organization_id", "workflows.id"],
            name="fk_workflow_version_owner",
        ),
        sa.PrimaryKeyConstraint("organization_id", "workflow_id", "version"),
        sa.UniqueConstraint(
            "organization_id",
            "workflow_id",
            "draft_revision",
            name="uq_workflow_publication",
        ),
    )
    op.execute("""
        CREATE FUNCTION reject_workflow_revision_change()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Published workflow versions are immutable';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER preserve_workflow_versions
        BEFORE UPDATE OR DELETE OR TRUNCATE ON workflow_versions
        FOR EACH STATEMENT EXECUTE FUNCTION reject_workflow_revision_change()
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("workflow_versions")
    op.drop_table("workflows")
    op.execute("DROP FUNCTION reject_workflow_revision_change()")
