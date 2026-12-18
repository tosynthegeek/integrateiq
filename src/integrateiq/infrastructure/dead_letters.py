"""Index only broker references matching the complete canonical dispatch."""

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.infrastructure.broker import DeadLetterReason, Message
from integrateiq.modules.executions.models import Outbox


async def record(
    session: AsyncSession, message: Message, reason: DeadLetterReason, count: int
) -> bool:
    recorded = await session.scalar(
        update(Outbox)
        .where(
            Outbox.organization_id == message.organization_id,
            Outbox.id == message.message_id,
            Outbox.generation == message.generation,
            Outbox.execution_id == message.execution_id,
            Outbox.due_at == message.due_at,
            Outbox.message_type == message.message_type,
            Outbox.dead_lettered_at.is_(None),
        )
        .values(
            dead_lettered_at=func.clock_timestamp(),
            dead_letter_reason=reason.value,
            delivery_count=count,
        )
        .returning(Outbox.id)
    )
    return recorded is not None
