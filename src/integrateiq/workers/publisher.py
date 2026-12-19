"""Publish one due outbox reference without holding a transaction across send."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.broker import Broker, Message
from integrateiq.modules.executions.models import Outbox

CLAIM_DURATION = timedelta(seconds=30)
SEND_TIMEOUT = 20


@dataclass(frozen=True)
class Claim:
    message: Message
    attempt: int
    traceparent: str | None = None


async def claim_next(sessions: async_sessionmaker[AsyncSession]) -> Claim | None:
    # Only the queue scan spans tenants. All subsequent writes use the
    # organization and message IDs from this locked row.
    query = (
        select(Outbox, func.clock_timestamp())
        .where(
            Outbox.published_at.is_(None),
            Outbox.due_at <= func.now(),
            or_(
                Outbox.claim_expires_at.is_(None), Outbox.claim_expires_at <= func.now()
            ),
        )
        .order_by(Outbox.due_at, Outbox.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    async with sessions.begin() as session:
        row = (await session.execute(query)).one_or_none()
        if row is None:
            return None
        entry, now = row
        entry.claim_expires_at = now + CLAIM_DURATION
        entry.attempts += 1
        message = Message(
            entry.organization_id,
            entry.id,
            entry.execution_id,
            entry.generation,
            entry.message_type,
            entry.due_at,
        )
        return Claim(message, entry.attempts, entry.traceparent)


async def mark_published(
    sessions: async_sessionmaker[AsyncSession], claim: Claim
) -> bool:
    # The monotonic attempt number fences a publisher whose send outlived
    # its claim. The replacement publisher uses the same message ID.
    async with sessions.begin() as session:
        marked = await session.scalar(
            update(Outbox)
            .where(
                Outbox.organization_id == claim.message.organization_id,
                Outbox.id == claim.message.message_id,
                Outbox.attempts == claim.attempt,
                Outbox.claim_expires_at > func.clock_timestamp(),
                Outbox.published_at.is_(None),
            )
            .values(published_at=func.clock_timestamp(), claim_expires_at=None)
            .returning(Outbox.id)
        )
        return marked is not None


async def publish_next(
    sessions: async_sessionmaker[AsyncSession], broker: Broker
) -> bool:
    claim = await claim_next(sessions)
    if claim is None:
        return False
    # Failure or cancellation leaves the committed claim to expire. A retry
    # is safe even if the broker committed but its response was lost.
    async with asyncio.timeout(SEND_TIMEOUT):
        with telemetry.span(
            "queue.publish",
            upstream=claim.traceparent,
            execution=claim.message.execution_id,
        ):
            await broker.send(claim.message)
    return await mark_published(sessions, claim)
