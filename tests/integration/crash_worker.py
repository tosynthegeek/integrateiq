"""Subprocess used only by test_delivery to simulate losing all process state."""

import asyncio
import os
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure.broker import Message
from integrateiq.infrastructure.database import create_engine
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.workers.publisher import publish_next


async def crash(stage: str) -> None:
    settings = Settings()
    assert settings.app_env == "test"
    assert "/integrateiq_test_" in settings.database_url.get_secret_value()

    class InterruptedBroker(LocalBroker):
        async def send(self, message: Message) -> None:
            if stage == "before_send":
                os._exit(42)
            await super().send(message)
            if stage == "after_send":
                os._exit(42)

    sessions = async_sessionmaker(create_engine(settings))
    broker = InterruptedBroker(sessions)
    assert await publish_next(sessions, broker)
    assert stage == "after_receive" and await broker.receive() is not None
    os._exit(42)


if __name__ == "__main__":
    asyncio.run(crash(sys.argv[1]))
