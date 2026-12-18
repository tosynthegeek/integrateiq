"""Immutable recovery plans. Every state change also writes an audit event."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.infrastructure.database import Base


class Proposal(Base):
    __tablename__ = "proposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "incident_id", "occurrence"],
            [
                "incident_occurrences.organization_id",
                "incident_occurrences.incident_id",
                "incident_occurrences.number",
            ],
            name="fk_proposal_evidence",
        ),
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "target_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_proposal_target",
        ),
        ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_proposal_result",
        ),
        *(
            ForeignKeyConstraint(
                ["organization_id", actor],
                ["memberships.organization_id", "memberships.user_id"],
                name=f"fk_proposal_{actor}",
            )
            for actor in ("requested_by", "approved_by", "applied_by")
        ),
        Index(
            "uq_proposal_plan",
            "organization_id",
            "incident_id",
            "occurrence",
            "incident_revision",
            "target_version",
            unique=True,
            postgresql_where=text("NOT superseded"),
        ),
        Index(
            "uq_applied_occurrence",
            "organization_id",
            "incident_id",
            "occurrence",
            unique=True,
            postgresql_where=text("execution_id IS NOT NULL"),
        ),
        CheckConstraint(
            "kind IN ('correction','repair') AND revision BETWEEN 1 AND 3 AND "
            "(revision>=2)=(approved_by IS NOT NULL) AND "
            "(revision>=2)=(approved_at IS NOT NULL) AND "
            "(revision=3)=(applied_by IS NOT NULL) AND "
            "(revision=3)=(applied_at IS NOT NULL) AND "
            "(revision=3)=(execution_id IS NOT NULL)",
            name="ck_proposal_state",
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    incident_id: Mapped[UUID]
    occurrence: Mapped[int]
    incident_revision: Mapped[int]
    workflow_id: Mapped[UUID]
    target_version: Mapped[int]
    kind: Mapped[str]
    plan: Mapped[dict[str, Any]] = mapped_column(JSON)
    superseded: Mapped[bool] = mapped_column(server_default=text("false"))
    revision: Mapped[int] = mapped_column(default=1)
    requested_by: Mapped[UUID]
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    approved_by: Mapped[UUID | None]
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_by: Mapped[UUID | None]
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_id: Mapped[UUID | None]
