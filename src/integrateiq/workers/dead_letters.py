"""Non-destructive Service Bus DLQ inspection. Only canonical references reach SQL."""

import argparse
import asyncio

import structlog
from azure.servicebus import ServiceBusSubQueue
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure.broker import DeadLetterReason
from integrateiq.infrastructure.database import create_engine
from integrateiq.infrastructure.dead_letters import record
from integrateiq.infrastructure.service_bus import decode, open_client

log = structlog.get_logger()


async def scan(
    settings: Settings, sessions: async_sessionmaker[AsyncSession], after: int = 0
) -> int:
    # A peek does not settle or abandon anyone else's delivery. Keep malformed
    # messages at the broker for platform operators without trusting a tenant ID.
    indexed = invalid = 0
    async with (
        open_client(settings) as client,
        client.get_queue_receiver(
            settings.service_bus_queue, sub_queue=ServiceBusSubQueue.DEAD_LETTER
        ) as receiver,
    ):
        for _ in range(20):
            batch = await receiver.peek_messages(
                max_message_count=50, sequence_number=after + 1, timeout=10
            )
            if not batch:
                break
            async with sessions.begin() as session:
                for raw in batch:
                    if raw.sequence_number is None or raw.sequence_number <= after:
                        raise ValueError("Missing or stale sequence number")
                    after = raw.sequence_number
                    try:
                        message = decode(raw)
                    except ValueError:
                        invalid += 1
                        continue
                    reason = DeadLetterReason.INVALID_MESSAGE
                    if raw.dead_letter_reason in (
                        "MaxDeliveryCountExceeded",
                        DeadLetterReason.DELIVERY_LIMIT.value,
                    ):
                        reason = DeadLetterReason.DELIVERY_LIMIT
                    elif (
                        raw.dead_letter_reason
                        == DeadLetterReason.UNSUPPORTED_MESSAGE.value
                    ):
                        reason = DeadLetterReason.UNSUPPORTED_MESSAGE
                    indexed += int(
                        await record(session, message, reason, raw.delivery_count or 0)
                    )
    log.info("dead_letters.scanned", after=after, indexed=indexed, invalid=invalid)
    return after


async def main(after: int) -> None:
    settings = Settings()
    engine = create_engine(settings)
    try:
        await scan(settings, async_sessionmaker(engine), after)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after", type=int, default=0)
    asyncio.run(main(parser.parse_args().after))
