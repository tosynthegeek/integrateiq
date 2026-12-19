"""Shared delivery semantics. The optional AMQP tests only use loopback."""

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from azure.servicebus import ServiceBusSubQueue
from azure.servicebus.aio import ServiceBusClient
from httpx import AsyncClient
from sqlalchemy import select
from workflow_helpers import Sessions, headers, submit

from integrateiq.core.config import Settings
from integrateiq.infrastructure.broker import (
    Broker,
    DeadLetterReason,
    Delivery,
    LeaseLost,
)
from integrateiq.infrastructure.local_broker import LocalBroker, LocalJob
from integrateiq.infrastructure.service_bus import (
    EMULATOR_CONNECTION,
    ServiceBusBroker,
    decode,
)
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.executions import service
from integrateiq.modules.executions.service import Claim, Outcome, Result
from integrateiq.modules.identity.seed import demo_id
from integrateiq.workers.__main__ import open_broker
from integrateiq.workers.consumer import consume_next
from integrateiq.workers.dead_letters import scan
from integrateiq.workers.publisher import publish_next

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
BACKENDS = ["local"]
if os.getenv("TEST_SERVICE_BUS_EMULATOR") == "1":
    BACKENDS.append("emulator")
QUEUE = "contract-tests"


@pytest_asyncio.fixture(params=BACKENDS)
async def broker(
    request: pytest.FixtureRequest, sessions: Sessions
) -> AsyncIterator[Broker]:
    if request.param == "local":
        yield LocalBroker(sessions, lease=timedelta(seconds=1))
    else:
        settings = Settings(
            app_env="test", broker_backend="emulator", service_bus_queue=QUEUE
        )
        async with open_broker(settings, sessions) as adapter:
            yield adapter


async def receive(broker: Broker) -> Delivery:
    async with asyncio.timeout(20):
        while (delivery := await broker.receive()) is None:
            await asyncio.sleep(0.05)
    return delivery


async def test_renew_and_acknowledge(
    client: AsyncClient, sessions: Sessions, broker: Broker
) -> None:
    message = await submit(client, sessions)
    from unittest.mock import patch

    parent = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    with patch("integrateiq.infrastructure.telemetry.parent", return_value=parent):
        await broker.send(message)
    first = await receive(broker)
    assert first.traceparent == parent
    assert first.message == message and first.delivery_count == 1
    with pytest.raises(LeaseLost):
        await broker.acknowledge(replace(first, token=uuid4()))
    with pytest.raises(LeaseLost):
        await broker.acknowledge(replace(first, message=replace(message, generation=5)))
    await asyncio.sleep(0.05)
    renewed = await broker.renew(first)
    assert renewed.token == first.token and renewed.expires_at > first.expires_at
    await broker.acknowledge(renewed)
    with pytest.raises(LeaseLost):
        await broker.renew(renewed)
    assert await broker.receive() is None


async def test_unsettled_lock_expires_and_message_returns(
    client: AsyncClient, sessions: Sessions, broker: Broker
) -> None:
    message = await submit(client, sessions)
    await broker.send(message)
    first = await receive(broker)
    await asyncio.sleep((first.expires_at - datetime.now(UTC)).total_seconds() + 0.2)
    with pytest.raises(LeaseLost):
        await broker.acknowledge(first)
    again = await receive(broker)
    assert again.message == message and again.delivery_count == 2
    assert first.token != again.token
    await broker.acknowledge(again)


async def test_dead_letter_is_terminal(
    client: AsyncClient, sessions: Sessions, broker: Broker
) -> None:
    message = await submit(client, sessions)
    await broker.send(message)
    delivery = await receive(broker)
    reason = DeadLetterReason.UNSUPPORTED_MESSAGE
    await broker.dead_letter(delivery, reason)
    with pytest.raises(LeaseLost):
        await broker.acknowledge(delivery)
    assert await broker.receive() is None
    if isinstance(broker, LocalBroker):
        async with sessions() as db:
            job = await db.get(LocalJob, (message.organization_id, message.message_id))
            assert job and job.dead_letter_reason == reason.value
    else:
        async with ServiceBusClient.from_connection_string(EMULATOR_CONNECTION) as bus:
            dlq = bus.get_queue_receiver(
                QUEUE, sub_queue=ServiceBusSubQueue.DEAD_LETTER
            )
            (raw,) = await dlq.receive_messages(max_message_count=1, max_wait_time=5)
            assert decode(raw) == message and raw.dead_letter_reason == reason.value
            await dlq.complete_message(raw)


async def test_duplicate_publication_runs_handler_once(
    client: AsyncClient, sessions: Sessions, broker: Broker
) -> None:
    calls = 0
    message = await submit(client, sessions)

    async def handler(claim: Claim) -> Result:
        nonlocal calls
        assert claim.message == message
        calls += 1
        return Result(Outcome.SUCCEEDED)

    assert await publish_next(sessions, broker)
    await broker.send(message)
    assert await consume_next(sessions, broker, uuid4(), handler)
    # The emulator queue explicitly disables duplicate detection. PostgreSQL
    # suppresses the second send, but the engine has to tolerate either case.
    second = await consume_next(sessions, broker, uuid4(), handler)
    assert second == isinstance(broker, ServiceBusBroker)
    assert calls == 1
    assert await broker.receive() is None


async def test_delayed_availability(
    client: AsyncClient, sessions: Sessions, broker: Broker
) -> None:
    message = await submit(client, sessions)
    scheduled = replace(message, due_at=datetime.now(UTC) + timedelta(seconds=3))
    await broker.send(scheduled)
    assert await broker.receive() is None
    delivery = await receive(broker)
    assert delivery.message == scheduled
    await broker.acknowledge(delivery)


async def test_inspect_and_redrive_exact_dispatch(
    client: AsyncClient, sessions: Sessions, broker: Broker
) -> None:
    msg = await submit(client, sessions)
    assert await publish_next(sessions, broker)
    delivery = await receive(broker)
    await broker.dead_letter(delivery, DeadLetterReason.DELIVERY_LIMIT)
    if isinstance(broker, ServiceBusBroker):
        settings = Settings(
            app_env="test", broker_backend="emulator", service_bus_queue=QUEUE
        )
        assert await scan(settings, sessions) > 0
        await scan(settings, sessions)
    root = "/api/v1/dead-letters"
    [letter] = (await client.get(root)).json()
    assert letter["can_redrive"] and letter["id"] == str(msg.message_id)
    assert (await client.get(root, headers=headers("tay", "south"))).json() == []
    route = root + "/" + letter["id"] + "/redrive"
    body = {"expected_generation": 1}
    assert (
        await client.post(route, json=body, headers=headers("sam"))
    ).status_code == 403
    assert (
        await client.post(route, json=body, headers=headers("tay", "south"))
    ).status_code == 404
    assert (
        await client.post(route, json={**body, "execution_id": str(uuid4())})
    ).status_code == 422
    assert (
        await client.post(route, json={"expected_generation": 2})
    ).status_code == 409
    results = await asyncio.gather(*(client.post(route, json=body) for _ in range(3)))
    assert sorted(r.status_code for r in results) == [202, 409, 409]
    assert await publish_next(sessions, broker)
    retry = await receive(broker)
    assert (
        retry.message.execution_id == msg.execution_id and retry.message.generation == 2
    )
    assert retry.message.message_id != msg.message_id
    await broker.acknowledge(retry)
    async with sessions() as db:
        assert await service.claim(db, msg, uuid4()) is None
        assert await db.scalar(
            select(AuditEvent.actor_id).filter_by(
                entity_id=msg.message_id, action="dispatch.redriven"
            )
        ) == demo_id("alex")
