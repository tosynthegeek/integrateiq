"""Test subprocess that exits at specific points without running cleanup."""

import asyncio
import os
import sys
from functools import partial
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fake_destination import ORDER, STEP, FakeDestination
from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure.broker import Message
from integrateiq.infrastructure.database import create_engine
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.modules.executions import service, writes
from integrateiq.modules.executions.runner import execute
from integrateiq.workers.consumer import consume_next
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
    if stage == "after_write":
        destination = FakeDestination(Path(sys.argv[2]))

        async def write_and_exit(claim: service.Claim) -> service.Result:
            result = await writes.execute(
                sessions, claim, STEP, destination.bind(ORDER)
            )
            assert result.outcome == service.Outcome.SUCCEEDED
            os._exit(42)

        await consume_next(sessions, broker, uuid4(), write_and_exit)
        raise AssertionError("Worker did not send the write")
    if stage == "during_read":
        settings.rest_allowed_origins = ["http://127.0.0.1:18080"]
        with patch(
            "integrateiq.connectors.rest.get_payment",
            side_effect=lambda *_: os._exit(42),
        ):
            await consume_next(
                sessions, broker, uuid4(), partial(execute, sessions, settings)
            )
        raise AssertionError("Worker did not start the read")
    assert stage == "after_receive" and await broker.receive() is not None
    os._exit(42)


if __name__ == "__main__":
    asyncio.run(crash(sys.argv[1]))
