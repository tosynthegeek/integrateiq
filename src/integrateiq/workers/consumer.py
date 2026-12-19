"""Run a supplied operation outside SQL transactions and settle after commit."""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.broker import Broker, DeadLetterReason, Delivery
from integrateiq.modules.executions import service

type Handler = Callable[[service.Claim], Coroutine[Any, Any, service.Result]]
RENEW_SECONDS = 10


async def consume_next(
    sessions: async_sessionmaker[AsyncSession],
    broker: Broker,
    owner: UUID,
    handler: Handler,
) -> bool:
    delivery = await broker.receive()
    if delivery is None:
        return False
    with telemetry.span(
        "queue.consume",
        upstream=delivery.traceparent,
        execution=delivery.message.execution_id,
    ):
        return await _consume(sessions, broker, owner, handler, delivery)


async def _consume(
    sessions: async_sessionmaker[AsyncSession],
    broker: Broker,
    owner: UUID,
    handler: Handler,
    delivery: Delivery,
) -> bool:
    if delivery.message.message_type != service.REQUESTED:
        await broker.dead_letter(delivery, DeadLetterReason.UNSUPPORTED_MESSAGE)
        return True

    async with sessions.begin() as session:
        claim = await service.claim(session, delivery.message, owner)
    if claim is None:
        # Duplicate, superseded or terminal. A crashed owner is recovered by SQL.
        await broker.acknowledge(delivery)
        return True

    # Acquiring the execution row may have taken longer than the delivery lease.
    delivery = await broker.renew(delivery)
    task = asyncio.create_task(handler(claim))
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=RENEW_SECONDS)
            if not done:
                delivery = await broker.renew(delivery)
                async with sessions.begin() as session:
                    await service.renew(session, claim)
        result = await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    with telemetry.span("execution.persist"):
        async with sessions.begin() as session:
            await service.finish(session, claim, result)
    telemetry.count("execution.transitions", outcome=result.outcome.value)
    await broker.acknowledge(delivery)
    return True
