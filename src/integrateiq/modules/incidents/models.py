from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.infrastructure.database import Base


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_incident_version",
        ),
        # Workflow-level failures have no step or connector.
        UniqueConstraint(
            "organization_id",
            "workflow_id",
            "workflow_version",
            "step_id",
            "connector",
            "category",
            "code",
            name="uq_incident_signature",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "status IN ('open','acknowledged','resolved') AND "
            "category IN ('failure','outcome_unknown','reconciliation') AND "
            "occurrence_count >= 0 AND revision >= 0",
            name="ck_incident_state",
        ),
        Index("ix_incident_history", "organization_id", "last_seen_at", "id"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workflow_id: Mapped[UUID]
    workflow_version: Mapped[int]
    step_id: Mapped[str | None]
    connector: Mapped[str | None]
    category: Mapped[str]
    code: Mapped[str]
    status: Mapped[str] = mapped_column(default="open")
    occurrence_count: Mapped[int] = mapped_column(default=0)
    revision: Mapped[int] = mapped_column(default=0)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def severity(self) -> str:
        return {
            "failure": "error",
            "outcome_unknown": "critical",
            "reconciliation": "warning",
        }[self.category]


class Occurrence(Base):
    __tablename__ = "incident_occurrences"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            name="fk_occurrence_incident",
        ),
        ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_occurrence_execution",
        ),
        ForeignKeyConstraint(
            ["organization_id", "run_id", "finding_number"],
            [
                "reconciliation_findings.organization_id",
                "reconciliation_findings.run_id",
                "reconciliation_findings.number",
            ],
            name="fk_occurrence_finding",
        ),
        CheckConstraint(
            "(execution_id IS NULL) <> (run_id IS NULL) AND "
            "(generation IS NULL) = (execution_id IS NULL) AND "
            "(finding_number IS NULL) = (run_id IS NULL) AND generation > 0",
            name="ck_occurrence_source",
        ),
        UniqueConstraint(
            "organization_id",
            "execution_id",
            "generation",
            name="uq_execution_occurrence",
        ),
        UniqueConstraint(
            "organization_id", "run_id", "finding_number", name="uq_finding_occurrence"
        ),
        Index("ix_occurrence_window", "organization_id", "incident_id", "seen_at"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    execution_id: Mapped[UUID | None]
    generation: Mapped[int | None]
    run_id: Mapped[UUID | None]
    finding_number: Mapped[int | None]
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AlertPolicy(Base):
    __tablename__ = "incident_policies"
    __table_args__ = (
        CheckConstraint(
            "threshold BETWEEN 1 AND 10000 AND "
            "window_seconds BETWEEN 1 AND 86400 AND "
            "cooldown_seconds BETWEEN 1 AND 604800",
            name="ck_incident_policy",
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id"), primary_key=True
    )
    threshold: Mapped[int]
    window_seconds: Mapped[int]
    cooldown_seconds: Mapped[int]


class Alert(Base):
    __tablename__ = "incident_alerts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "incident_id", "number"],
            [
                "incident_occurrences.organization_id",
                "incident_occurrences.incident_id",
                "incident_occurrences.number",
            ],
            name="fk_alert_occurrence",
        ),
        Index("ix_incident_alerts", "organization_id", "created_at"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    threshold: Mapped[int]
    window_seconds: Mapped[int]
    cooldown_seconds: Mapped[int]
