"""Commit cursor movement and quarantine under the execution's fencing lock."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    UniqueConstraint,
    func,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.connectors.batch import Page, Window
from integrateiq.infrastructure.database import Base

SCOPE = ["organization_id", "workflow_id", "step_id", "source", "partition"]


class Checkpoint(Base):
    __tablename__ = "checkpoints"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "workflow_id"],
            ["workflows.organization_id", "workflows.id"],
            name="fk_checkpoint_workflow",
        ),
        CheckConstraint(
            "revision > 0 AND watermark >= 0 AND "
            "(snapshot IS NULL) = (after_key IS NULL) AND "
            "(after_time IS NULL) = (after_key IS NULL)",
            name="ck_checkpoint_cursor",
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    workflow_id: Mapped[UUID] = mapped_column(primary_key=True)
    step_id: Mapped[str] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(primary_key=True)
    partition: Mapped[str] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)
    watermark: Mapped[int] = mapped_column(BigInteger)
    after_time: Mapped[int | None] = mapped_column(BigInteger)
    after_key: Mapped[str | None]
    snapshot: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Quarantine(Base):
    __tablename__ = "quarantine"
    __table_args__ = (
        ForeignKeyConstraint(
            SCOPE,
            ["checkpoints." + field for field in SCOPE],
            name="fk_quarantine_checkpoint",
        ),
        UniqueConstraint(*SCOPE, "source_time", "source_key", name="uq_quarantine_row"),
    )
    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workflow_id: Mapped[UUID]
    step_id: Mapped[str]
    source: Mapped[str]
    partition: Mapped[str]
    source_time: Mapped[int] = mapped_column(BigInteger)
    source_key: Mapped[str]
    reason: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


@dataclass(frozen=True)
class Cursor:
    source: str
    partition: str
    revision: int = 0
    watermark: int = 0
    continuation: tuple[int, str, int] | None = None

    def window(self, limit: int, overlap: int) -> Window:
        if self.continuation is not None:
            stamp, key, snapshot = self.continuation
            return Window((stamp, key), snapshot, limit)
        return Window((max(0, self.watermark - overlap), ""), None, limit)


async def load(
    session: AsyncSession,
    tenant: UUID,
    workflow: UUID,
    step: str,
    source: str,
    partition: str,
) -> Cursor:
    saved = await session.get(Checkpoint, (tenant, workflow, step, source, partition))
    if saved is None:
        return Cursor(source, partition)
    continuation = None
    if saved.snapshot is not None:
        assert saved.after_time is not None and saved.after_key
        continuation = (saved.after_time, saved.after_key, saved.snapshot)
    return Cursor(source, partition, saved.revision, saved.watermark, continuation)


@dataclass(frozen=True)
class Advance:
    cursor: Cursor
    page: Page

    async def save(
        self, session: AsyncSession, tenant: UUID, workflow: UUID, step: str
    ) -> bool:
        cursor, page = self.cursor, self.page
        scope = dict(
            organization_id=tenant,
            workflow_id=workflow,
            step_id=step,
            source=cursor.source,
            partition=cursor.partition,
        )
        stamp, key = page.rows[-1].position if page.rows else (0, "")
        values = dict(
            revision=cursor.revision + 1,
            watermark=max(cursor.watermark, stamp),
            after_time=stamp if page.more else None,
            after_key=key if page.more else None,
            snapshot=page.snapshot if page.more else None,
            updated_at=func.now(),
        )
        if cursor.revision:
            statement = (
                update(Checkpoint)
                .filter_by(**scope, revision=cursor.revision)
                .values(**values)
            )
        else:
            statement = (
                insert(Checkpoint).values(**scope, **values).on_conflict_do_nothing()
            )
        if await session.scalar(statement.returning(Checkpoint.revision)) is None:
            return False
        rejected = [
            dict(
                **scope,
                source_time=row.position[0],
                source_key=row.position[1],
                reason="invalid_shipment"
                if cursor.source == "import_shipments"
                else "invalid_customer",
            )
            for row in page.rows
            if row.value is None
        ]
        if rejected:
            await session.execute(
                insert(Quarantine)
                .values(rejected)
                .on_conflict_do_nothing(constraint="uq_quarantine_row")
            )
        return True
