"""Approved reference versions and a separate, durable diagnostic queue."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKeyConstraint,
    Index,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.infrastructure.database import Base


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "approved_by"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_document_admin",
        ),
        CheckConstraint(
            "version > 0 AND parts BETWEEN 1 AND 32", name="ck_document_parts"
        ),
        Index(
            "uq_document_current",
            "organization_id",
            "id",
            unique=True,
            postgresql_where=text("retired_at IS NULL"),
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    parts: Mapped[int]
    digest: Mapped[str]
    approved_by: Mapped[UUID]
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    indexed: Mapped[bool] = mapped_column(default=False)


class Chunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "document_id", "version"],
            ["documents.organization_id", "documents.id", "documents.version"],
            name="fk_chunk_version",
        ),
        Index("ix_chunk_search", "terms", postgresql_using="gin"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[str]
    terms: Mapped[Any] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', content)", persisted=True)
    )


class Diagnosis(Base):
    __tablename__ = "diagnoses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "incident_id", "occurrence"],
            [
                "incident_occurrences.organization_id",
                "incident_occurrences.incident_id",
                "incident_occurrences.number",
            ],
            name="fk_diagnosis_occurrence",
        ),
        ForeignKeyConstraint(
            ["organization_id", "requested_by"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_diagnosis_actor",
        ),
        CheckConstraint(
            "status IN ('pending','running','complete','abstained','failed','stale') "
            "AND (status='running')=(lease_until IS NOT NULL) AND "
            "(status IN ('complete','abstained'))=(result IS NOT NULL)",
            name="ck_diagnosis_state",
        ),
        Index(
            "uq_diagnosis_snapshot",
            "organization_id",
            "incident_id",
            "revision",
            "corpus",
            "configuration",
            unique=True,
            postgresql_where=text("status NOT IN ('failed','stale')"),
        ),
        Index(
            "ix_diagnosis_due",
            "created_at",
            postgresql_where=text("status IN ('pending','running')"),
        ),
        Index("ix_diagnosis_rate", "organization_id", "created_at"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    incident_id: Mapped[UUID]
    revision: Mapped[int]
    occurrence: Mapped[int]
    corpus: Mapped[int]
    configuration: Mapped[str]
    requested_by: Mapped[UUID]
    status: Mapped[str] = mapped_column(default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    latency_ms: Mapped[int | None]
    tokens: Mapped[int | None]
    deployment: Mapped[str]
    prompt_version: Mapped[str]


class Conversation(Base):
    __tablename__ = "assistant_conversations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_conversation_owner",
        ),
        Index("ix_conversation_expiry", "expires_at"),
        Index("ix_conversation_recent", "organization_id", "created_at"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    history: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    attempts: Mapped[int] = mapped_column(default=0)
