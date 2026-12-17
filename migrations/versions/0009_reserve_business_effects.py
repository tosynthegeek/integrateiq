"""Reserve business effects and link write and verification attempts."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "business_effects",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("operation_key", sa.Uuid(), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("business_key_hash", sa.LargeBinary(), nullable=False),
        sa.Column("request_hash", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("external_reference", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.PrimaryKeyConstraint("organization_id", "operation_key"),
        sa.UniqueConstraint(
            "organization_id",
            "destination_id",
            "operation",
            "business_key_hash",
            name="uq_business_effect",
        ),
        sa.CheckConstraint(
            "octet_length(business_key_hash) = 32 AND octet_length(request_hash) = 32",
            name="ck_effect_hashes",
        ),
        sa.CheckConstraint(
            "status IN ('unresolved', 'confirmed', 'retryable', 'rejected') AND "
            "(status = 'confirmed') = (external_reference IS NOT NULL)",
            name="ck_effect_status",
        ),
    )
    op.add_column("executions", sa.Column("verification_key", sa.Uuid()))
    op.add_column("step_attempts", sa.Column("operation_key", sa.Uuid()))
    op.add_column(
        "step_attempts",
        sa.Column("kind", sa.String(), server_default="read", nullable=False),
    )
    op.create_foreign_key(
        "fk_execution_verification",
        "executions",
        "business_effects",
        ["organization_id", "verification_key"],
        ["organization_id", "operation_key"],
    )
    op.create_foreign_key(
        "fk_attempt_effect",
        "step_attempts",
        "business_effects",
        ["organization_id", "operation_key"],
        ["organization_id", "operation_key"],
    )
    op.create_check_constraint(
        "ck_attempt_kind",
        "step_attempts",
        "kind IN ('read', 'write', 'verify', 'reuse') AND "
        "(kind = 'read') = (operation_key IS NULL)",
    )
    op.drop_constraint("ck_attempt_status", "step_attempts", type_="check")
    op.create_check_constraint(
        "ck_attempt_status",
        "step_attempts",
        "status IN ('running', 'succeeded', 'failed', 'interrupted', "
        "'outcome_unknown') AND (status = 'running') = (finished_at IS NULL)",
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM business_effects) THEN
                RAISE EXCEPTION 'Cannot discard business effect history';
            END IF;
        END $$
    """)
    op.drop_constraint("ck_attempt_status", "step_attempts", type_="check")
    op.create_check_constraint(
        "ck_attempt_status",
        "step_attempts",
        "status IN ('running', 'succeeded', 'failed', 'interrupted') AND "
        "(status = 'running') = (finished_at IS NULL)",
    )
    op.drop_constraint("ck_attempt_kind", "step_attempts", type_="check")
    op.drop_constraint("fk_attempt_effect", "step_attempts", type_="foreignkey")
    op.drop_constraint("fk_execution_verification", "executions", type_="foreignkey")
    op.drop_column("step_attempts", "kind")
    op.drop_column("step_attempts", "operation_key")
    op.drop_column("executions", "verification_key")
    op.drop_table("business_effects")
