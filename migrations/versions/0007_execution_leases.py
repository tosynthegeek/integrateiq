"""Fence execution leases and persist retry schedules."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for name in ("fencing_token", "retry_count"):
        op.add_column(
            "executions",
            sa.Column(name, sa.Integer(), nullable=False, server_default="0"),
        )
    for name in ("lease_expires_at", "deadline_at", "next_attempt_at"):
        op.add_column("executions", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column("executions", sa.Column("lease_owner", sa.Uuid()))
    op.add_column("executions", sa.Column("failure_code", sa.String()))
    op.drop_constraint("ck_execution_status", "executions", type_="check")
    op.create_check_constraint(
        "ck_execution_status",
        "executions",
        "status IN ('pending', 'running', 'retry_wait', 'succeeded', "
        "'failed', 'outcome_unknown')",
    )
    op.create_check_constraint(
        "ck_execution_lease",
        "executions",
        "(status = 'running') = (lease_owner IS NOT NULL) AND "
        "(status = 'running') = (lease_expires_at IS NOT NULL) AND "
        "(status <> 'running' OR (deadline_at IS NOT NULL AND "
        "lease_expires_at <= deadline_at))",
    )
    op.create_check_constraint(
        "ck_execution_retry",
        "executions",
        "(status = 'retry_wait') = (next_attempt_at IS NOT NULL) AND "
        "retry_count >= 0 AND fencing_token >= 0",
    )
    op.create_index(
        "ix_execution_expiry",
        "executions",
        ["lease_expires_at"],
        postgresql_where=sa.text("lease_expires_at IS NOT NULL"),
    )
    op.create_index(
        "ix_execution_retry",
        "executions",
        ["next_attempt_at"],
        postgresql_where=sa.text("next_attempt_at IS NOT NULL"),
    )
    op.create_index(
        "ix_execution_deadline",
        "executions",
        ["deadline_at"],
        postgresql_where=sa.text("status IN ('pending', 'retry_wait')"),
    )


def downgrade() -> None:
    # A pre-lease worker cannot safely interpret work already started.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM executions WHERE fencing_token > 0) THEN
                RAISE EXCEPTION 'Cannot discard execution fencing history';
            END IF;
        END $$
    """)
    for name in ("expiry", "retry", "deadline"):
        op.drop_index(f"ix_execution_{name}", table_name="executions")
    for name in ("lease", "retry", "status"):
        op.drop_constraint(f"ck_execution_{name}", "executions", type_="check")
    op.create_check_constraint(
        "ck_execution_status", "executions", "status IN ('pending')"
    )
    for name in (
        "lease_owner",
        "lease_expires_at",
        "fencing_token",
        "deadline_at",
        "next_attempt_at",
        "retry_count",
        "failure_code",
    ):
        op.drop_column("executions", name)
