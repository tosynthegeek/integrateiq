"""Register gateway receipts, retain transport failures and version memberships."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def _trigger(kinds: str) -> None:
    op.drop_constraint("ck_trigger_source", "trigger_events", type_="check")
    op.create_check_constraint(
        "ck_trigger_source",
        "trigger_events",
        f"(kind IN ({kinds}) AND actor_id IS NOT NULL AND event_type IS NULL) OR "
        "(kind='webhook' AND actor_id IS NULL AND event_type IS NOT NULL) OR "
        "(kind='schedule' AND actor_id IS NULL AND event_type IS NULL)",
    )


def upgrade() -> None:
    _trigger("'manual','repair','gateway'")
    op.add_column(
        "memberships",
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "memberships",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_check_constraint("ck_membership_revision", "memberships", "revision>0")
    op.add_column("outbox", sa.Column("dead_lettered_at", sa.DateTime(timezone=True)))
    op.add_column("outbox", sa.Column("dead_letter_reason", sa.String()))
    op.add_column("outbox", sa.Column("delivery_count", sa.Integer()))
    op.add_column("outbox", sa.Column("redriven_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_dispatch_dead_letter",
        "outbox",
        "(dead_lettered_at IS NULL)=(dead_letter_reason IS NULL) AND "
        "(dead_lettered_at IS NULL)=(delivery_count IS NULL) AND "
        "delivery_count>=0 AND "
        "(redriven_at IS NULL OR dead_lettered_at IS NOT NULL)",
    )
    op.create_index(
        "ix_dispatch_dead_letters",
        "outbox",
        ["organization_id", "dead_lettered_at", "id"],
        postgresql_where=sa.text("dead_lettered_at IS NOT NULL"),
    )
    op.execute("""
        UPDATE outbox o SET dead_lettered_at=j.settled_at,
            dead_letter_reason=j.dead_letter_reason,delivery_count=j.delivery_count
        FROM local_jobs j WHERE j.dead_letter_reason IS NOT NULL
        AND (o.organization_id,o.id,o.execution_id,o.generation,
             o.message_type,o.due_at)=
            (j.organization_id,j.message_id,j.execution_id,j.generation,
             j.message_type,j.due_at)
    """)


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("""
        SELECT EXISTS (SELECT FROM memberships WHERE revision>1 OR NOT active)
        OR EXISTS (SELECT FROM trigger_events WHERE kind='gateway')
        OR EXISTS (SELECT FROM workflow_versions
                   WHERE definition->'trigger'->>'type'='gateway')
        OR EXISTS (SELECT FROM workflows WHERE draft->'trigger'->>'type'='gateway')
        OR EXISTS (SELECT FROM outbox WHERE dead_lettered_at IS NOT NULL)
    """)
    ):
        raise RuntimeError("Cannot discard gateway, membership or dead-letter history")
    op.drop_index("ix_dispatch_dead_letters", table_name="outbox")
    op.drop_constraint("ck_dispatch_dead_letter", "outbox", type_="check")
    for column in (
        "redriven_at",
        "delivery_count",
        "dead_letter_reason",
        "dead_lettered_at",
    ):
        op.drop_column("outbox", column)
    op.drop_constraint("ck_membership_revision", "memberships", type_="check")
    op.drop_column("memberships", "revision")
    op.drop_column("memberships", "active")
    _trigger("'manual','repair'")
