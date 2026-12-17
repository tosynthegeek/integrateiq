"""Keep one original per receipt and link explicitly authorized replays."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def statuses(cancel: bool) -> None:
    extra = ", 'cancelled'" if cancel else ""
    for table, name, allowed in (
        (
            "executions",
            "ck_execution_status",
            "'pending', 'running', 'retry_wait', 'succeeded', "
            "'failed', 'outcome_unknown'",
        ),
        (
            "step_executions",
            "ck_step_status",
            "'running', 'retry_wait', 'interrupted', 'succeeded', 'failed', "
            "'skipped', 'outcome_unknown'",
        ),
    ):
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"status IN ({allowed}{extra})")


def upgrade() -> None:
    op.add_column(
        "executions",
        sa.Column(
            "cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column("executions", sa.Column("replay_of", sa.Uuid()))
    op.add_column("executions", sa.Column("replay_request_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_replay_source",
        "executions",
        "executions",
        ["organization_id", "replay_of"],
        ["organization_id", "id"],
    )
    op.create_check_constraint(
        "ck_replay_source",
        "executions",
        "(replay_of IS NULL) = (replay_request_id IS NULL) AND replay_of <> id",
    )
    # NULL replay fields identify the sole original. The same index serves
    # both receipt history and exact replay request lookups (PostgreSQL 15+).
    op.create_unique_constraint(
        "uq_replay_request",
        "executions",
        ["organization_id", "trigger_event_id", "replay_of", "replay_request_id"],
        postgresql_nulls_not_distinct=True,
    )
    op.drop_constraint("uq_execution_receipt", "executions", type_="unique")
    statuses(True)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM executions WHERE replay_of IS NOT NULL
                       OR cancel_requested OR status = 'cancelled') THEN
                RAISE EXCEPTION 'Cannot discard recovery history';
            END IF;
        END $$
    """)
    statuses(False)
    op.create_unique_constraint(
        "uq_execution_receipt", "executions", ["organization_id", "trigger_event_id"]
    )
    op.drop_constraint("uq_replay_request", "executions", type_="unique")
    op.drop_constraint("ck_replay_source", "executions", type_="check")
    op.drop_constraint("fk_replay_source", "executions", type_="foreignkey")
    for column in ("replay_request_id", "replay_of", "cancel_requested"):
        op.drop_column("executions", column)
