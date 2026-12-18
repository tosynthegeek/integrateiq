from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.infrastructure.database import Base


class Schedule(Base):
    """One timer per workflow. Its rules belong to the pinned publication."""

    __tablename__ = "schedules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_schedule_version",
        ),
        CheckConstraint(
            "(last_due_at IS NULL) = (last_decision IS NULL) AND "
            "last_decision IN ('dispatched', 'coalesced', 'missed', 'overlap')",
            name="ck_schedule_decision",
        ),
        Index("ix_schedule_due", "next_due_at", "organization_id", "workflow_id"),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    workflow_id: Mapped[UUID] = mapped_column(primary_key=True)
    workflow_version: Mapped[int]
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_decision: Mapped[str | None]
