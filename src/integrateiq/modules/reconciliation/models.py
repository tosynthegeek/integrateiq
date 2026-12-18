from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.infrastructure.database import Base


class RuleVersion(Base):
    __tablename__ = "reconciliation_rules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_reconciliation_workflow",
        ),
        CheckConstraint(
            "revision > 0 AND (current OR next_due_at IS NULL)",
            name="ck_reconciliation_revision",
        ),
        Index(
            "uq_current_rule",
            "organization_id",
            "id",
            unique=True,
            postgresql_where=text("current"),
        ),
        Index(
            "ix_reconciliation_due",
            "next_due_at",
            postgresql_where=text("next_due_at IS NOT NULL"),
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    workflow_id: Mapped[UUID]
    workflow_version: Mapped[int]
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)
    current: Mapped[bool] = mapped_column(default=True)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Run(Base):
    """A durable work item. Each lease covers a single bounded page."""

    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "rule_id", "revision"],
            [
                "reconciliation_rules.organization_id",
                "reconciliation_rules.id",
                "reconciliation_rules.revision",
            ],
            name="fk_run_rule",
        ),
        UniqueConstraint(
            "organization_id",
            "rule_id",
            "trigger",
            "request_key",
            name="uq_reconciliation_request",
        ),
        CheckConstraint(
            "trigger IN ('manual','schedule') AND "
            "status IN ('pending','running','completed','failed') AND "
            "(status='running')=(lease IS NOT NULL) AND "
            "(status IN ('completed','failed'))=(finished_at IS NOT NULL) AND "
            "(status='failed')=(error_code IS NOT NULL) AND "
            "checked >= discrepancies AND discrepancies >= 0 AND attempts >= 0",
            name="ck_reconciliation_run",
        ),
        Index(
            "uq_reconciliation_active",
            "organization_id",
            "rule_id",
            unique=True,
            postgresql_where=text("finished_at IS NULL"),
        ),
        Index(
            "ix_reconciliation_ready",
            "ready_at",
            postgresql_where=text("finished_at IS NULL"),
        ),
        Index("ix_reconciliation_history", "organization_id", "rule_id", "id"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    rule_id: Mapped[UUID]
    revision: Mapped[int]
    trigger: Mapped[str]
    request_key: Mapped[str]
    status: Mapped[str] = mapped_column(default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(default=0)
    cursor: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    checked: Mapped[int] = mapped_column(default=0)
    discrepancies: Mapped[int] = mapped_column(default=0)
    error_code: Mapped[str | None]


class Finding(Base):
    __tablename__ = "reconciliation_findings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["reconciliation_runs.organization_id", "reconciliation_runs.id"],
            name="fk_finding_run",
        ),
        CheckConstraint(
            "number > 0 AND "
            "kind IN ('missing','duplicate','late','mismatch','unverifiable')",
            name="ck_finding_kind",
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    record_key: Mapped[str]
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)
