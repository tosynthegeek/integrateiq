"""PostgreSQL development queue. Each operation owns a short transaction."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.broker import (
    DeadLetterReason,
    Delivery,
    LeaseLost,
    Message,
)
from integrateiq.infrastructure.database import Base
from integrateiq.infrastructure.dead_letters import record


class LocalJob(Base):
    __tablename__ = "local_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_local_job_execution",
        ),
        CheckConstraint(
            "generation > 0 AND delivery_count >= 0", name="ck_local_job_counts"
        ),
        CheckConstraint(
            "lease_token IS NULL OR (delivery_count > 0 AND settled_at IS NULL)",
            name="ck_local_job_lease",
        ),
        CheckConstraint(
            "dead_letter_reason IS NULL OR settled_at IS NOT NULL",
            name="ck_local_job_dead_letter",
        ),
        Index(
            "ix_local_jobs_available",
            "available_at",
            "message_id",
            postgresql_where=text("settled_at IS NULL"),
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    execution_id: Mapped[UUID]
    generation: Mapped[int]
    message_type: Mapped[str]
    traceparent: Mapped[str | None] = mapped_column(String(55))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Starts at due_at and moves to the lease expiry on receive or renewal.
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None]
    delivery_count: Mapped[int] = mapped_column(default=0)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_letter_reason: Mapped[str | None]

    def message(self) -> Message:
        return Message(
            self.organization_id,
            self.message_id,
            self.execution_id,
            self.generation,
            self.message_type,
            self.due_at,
        )


class LocalBroker:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        lease: timedelta = timedelta(seconds=30),
        max_deliveries: int = 10,
    ) -> None:
        if lease <= timedelta(0) or max_deliveries < 1:
            raise ValueError("Lease duration and delivery limit must be positive")
        self.sessions = sessions
        self.lease = lease
        self.max_deliveries = max_deliveries

    async def send(self, message: Message) -> None:
        async with self.sessions.begin() as session:
            inserted = await session.scalar(
                insert(LocalJob)
                .values(
                    organization_id=message.organization_id,
                    message_id=message.message_id,
                    execution_id=message.execution_id,
                    generation=message.generation,
                    message_type=message.message_type,
                    due_at=message.due_at,
                    available_at=message.due_at,
                    traceparent=telemetry.parent(),
                )
                .on_conflict_do_nothing(
                    index_elements=[LocalJob.organization_id, LocalJob.message_id]
                )
                .returning(LocalJob.message_id)
            )
            if inserted is None:
                # A resend must never reopen an acknowledged or leased job.
                job = await session.get(
                    LocalJob, (message.organization_id, message.message_id)
                )
                if job is None or job.message() != message:
                    raise ValueError("Conflicting broker message ID")

    async def receive(self) -> Delivery | None:
        query = (
            select(LocalJob)
            .where(
                LocalJob.settled_at.is_(None),
                LocalJob.available_at <= func.now(),
            )
            .order_by(LocalJob.available_at, LocalJob.message_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        while True:
            async with self.sessions.begin() as session:
                job = await session.scalar(query)
                if job is None:
                    return None
                now = await _clock(session)
                if job.delivery_count >= self.max_deliveries:
                    job.lease_token = None
                    job.settled_at = now
                    job.dead_letter_reason = DeadLetterReason.DELIVERY_LIMIT
                    await record(
                        session,
                        job.message(),
                        DeadLetterReason.DELIVERY_LIMIT,
                        job.delivery_count,
                    )
                    continue
                token = uuid4()
                job.lease_token = token
                job.delivery_count += 1
                job.available_at = now + self.lease
                return Delivery(
                    job.message(),
                    token,
                    job.delivery_count,
                    job.available_at,
                    job.traceparent,
                )

    async def _locked(
        self, session: AsyncSession, delivery: Delivery
    ) -> tuple[LocalJob, datetime]:
        message = delivery.message
        job = await session.get(
            LocalJob,
            (message.organization_id, message.message_id),
            with_for_update=True,
        )
        # Measure time after acquiring the lock, including any wait for a writer.
        now = await _clock(session)
        if (
            job is None
            or job.lease_token != delivery.token
            or job.available_at <= now
            or job.message() != message
        ):
            raise LeaseLost
        return job, now

    async def renew(self, delivery: Delivery) -> Delivery:
        async with self.sessions.begin() as session:
            job, now = await self._locked(session, delivery)
            job.available_at = now + self.lease
            return Delivery(
                job.message(),
                delivery.token,
                job.delivery_count,
                job.available_at,
                job.traceparent,
            )

    async def acknowledge(self, delivery: Delivery) -> None:
        await self._settle(delivery, None)

    async def dead_letter(self, delivery: Delivery, reason: DeadLetterReason) -> None:
        await self._settle(delivery, reason)

    async def _settle(
        self, delivery: Delivery, reason: DeadLetterReason | None
    ) -> None:
        async with self.sessions.begin() as session:
            job, now = await self._locked(session, delivery)
            job.lease_token = None
            job.settled_at = now
            job.dead_letter_reason = reason
            if reason:
                await record(session, job.message(), reason, job.delivery_count)


async def _clock(session: AsyncSession) -> datetime:
    return (await session.execute(select(func.clock_timestamp()))).scalar_one()
