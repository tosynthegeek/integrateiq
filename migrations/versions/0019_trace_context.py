"""Persist W3C trace context across outbox publication and local delivery."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = depends_on = None


def upgrade() -> None:
    for table in ("outbox", "local_jobs"):
        op.add_column(table, sa.Column("traceparent", sa.String(55), nullable=True))


def downgrade() -> None:
    for table in ("local_jobs", "outbox"):
        op.drop_column(table, "traceparent")
