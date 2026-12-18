"""Retain private assistant sessions and preserve replaced recovery plans."""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = depends_on = None


def upgrade() -> None:
    op.create_table(
        "assistant_conversations",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("history", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_conversation_owner",
        ),
        sa.PrimaryKeyConstraint("organization_id", "user_id", "id"),
    )
    op.create_index(
        "ix_conversation_expiry",
        "assistant_conversations",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_conversation_recent",
        "assistant_conversations",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.add_column(
        "proposals",
        sa.Column(
            "superseded", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.drop_constraint(op.f("uq_proposal_plan"), "proposals", type_="unique")
    op.create_index(
        "uq_proposal_plan",
        "proposals",
        [
            "organization_id",
            "incident_id",
            "occurrence",
            "incident_revision",
            "target_version",
        ],
        unique=True,
        postgresql_where=sa.text("NOT superseded"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM assistant_conversations) "
            "OR EXISTS (SELECT FROM proposals WHERE superseded)"
        )
    ):
        raise RuntimeError(
            "Archive conversations and superseded proposals before downgrade"
        )
    op.drop_index(
        "uq_proposal_plan",
        table_name="proposals",
        postgresql_where=sa.text("NOT superseded"),
    )
    op.create_unique_constraint(
        op.f("uq_proposal_plan"),
        "proposals",
        [
            "organization_id",
            "incident_id",
            "occurrence",
            "incident_revision",
            "target_version",
        ],
        postgresql_nulls_not_distinct=False,
    )
    op.drop_column("proposals", "superseded")
    op.drop_index("ix_conversation_recent", table_name="assistant_conversations")
    op.drop_index("ix_conversation_expiry", table_name="assistant_conversations")
    op.drop_table("assistant_conversations")
