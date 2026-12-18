"""Index approved document versions and queue incident diagnoses."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "documents",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("parts", sa.Integer(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=False),
        sa.Column(
            "approved_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("indexed", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "version > 0 AND parts BETWEEN 1 AND 32", name="ck_document_parts"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "approved_by"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_document_admin",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id", "version"),
    )
    op.create_index(
        "uq_document_current",
        "documents",
        ["organization_id", "id"],
        unique=True,
        postgresql_where=sa.text("retired_at IS NULL"),
    )
    op.create_table(
        "document_chunks",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column(
            "terms",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', content)", persisted=True),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "document_id", "version"],
            ["documents.organization_id", "documents.id", "documents.version"],
            name="fk_chunk_version",
        ),
        sa.PrimaryKeyConstraint("organization_id", "document_id", "version", "number"),
    )
    op.create_index(
        "ix_chunk_search",
        "document_chunks",
        ["terms"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_table(
        "diagnoses",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("occurrence", sa.Integer(), nullable=False),
        sa.Column("corpus", sa.Integer(), nullable=False),
        sa.Column("configuration", sa.String(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("tokens", sa.Integer(), nullable=True),
        sa.Column("deployment", sa.String(), nullable=False),
        sa.Column("prompt_version", sa.String(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','running','complete','abstained','failed','stale') "
            "AND (status='running')=(lease_until IS NOT NULL) AND "
            "(status IN ('complete','abstained'))=(result IS NOT NULL)",
            name="ck_diagnosis_state",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id", "occurrence"],
            [
                "incident_occurrences.organization_id",
                "incident_occurrences.incident_id",
                "incident_occurrences.number",
            ],
            name="fk_diagnosis_occurrence",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "requested_by"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_diagnosis_actor",
        ),
        sa.PrimaryKeyConstraint("organization_id", "id"),
    )
    op.create_index(
        "ix_diagnosis_due",
        "diagnoses",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending','running')"),
    )
    op.create_index(
        "ix_diagnosis_rate",
        "diagnoses",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "uq_diagnosis_snapshot",
        "diagnoses",
        ["organization_id", "incident_id", "revision", "corpus", "configuration"],
        unique=True,
        postgresql_where=sa.text("status NOT IN ('failed','stale')"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM documents) OR EXISTS (SELECT FROM diagnoses)"
        )
    ):
        raise RuntimeError("Cannot discard approved documents or diagnosis history")
    op.drop_index(
        "uq_diagnosis_snapshot",
        table_name="diagnoses",
        postgresql_where=sa.text("status NOT IN ('failed','stale')"),
    )
    op.drop_index("ix_diagnosis_rate", table_name="diagnoses")
    op.drop_index(
        "ix_diagnosis_due",
        table_name="diagnoses",
        postgresql_where=sa.text("status IN ('pending','running')"),
    )
    op.drop_table("diagnoses")
    op.drop_index(
        "ix_chunk_search", table_name="document_chunks", postgresql_using="gin"
    )
    op.drop_table("document_chunks")
    op.drop_index(
        "uq_document_current",
        table_name="documents",
        postgresql_where=sa.text("retired_at IS NULL"),
    )
    op.drop_table("documents")
