import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from azure.servicebus import ServiceBusReceivedMessage, ServiceBusReceiveMode
from azure.servicebus.aio import ServiceBusReceiver, ServiceBusSender
from azure.servicebus.amqp import AmqpMessageBodyType
from azure.servicebus.exceptions import MessageLockLostError, ServiceBusError
from pydantic import ValidationError

from integrateiq.core.config import Settings
from integrateiq.infrastructure.broker import BrokerUnavailable, LeaseLost, Message
from integrateiq.infrastructure.service_bus import (
    ServiceBusBroker,
    encode,
    open_service_bus,
)


@pytest.fixture
def message() -> Message:
    return Message(
        uuid4(), uuid4(), uuid4(), 1, "execution.requested", datetime.now(UTC)
    )


def received(message: Message) -> MagicMock:
    sent = encode(message)
    raw = MagicMock(spec=ServiceBusReceivedMessage)
    raw.message_id = sent.message_id
    raw.body_type = AmqpMessageBodyType.DATA
    raw.body = list(sent.body)
    raw.delivery_count = 0
    raw.lock_token = uuid4()
    raw.locked_until_utc = datetime.now(UTC) + timedelta(seconds=30)
    return raw


def test_envelope_has_only_execution_references_and_stable_id(message: Message) -> None:
    wire = encode(message)
    assert wire.content_type == "application/json"
    assert json.loads(b"".join(wire.body)).keys() == asdict(message).keys()
    assert wire.message_id == encode(message).message_id
    assert (
        wire.message_id != encode(replace(message, organization_id=uuid4())).message_id
    )
    assert wire.scheduled_enqueue_time_utc is None
    due = message.due_at + timedelta(minutes=1)
    assert encode(replace(message, due_at=due)).scheduled_enqueue_time_utc == due


@pytest.mark.parametrize(
    "case", ["bad_json", "oversize", "extra", "generation", "id", "body_type"]
)
@pytest.mark.asyncio
async def test_malformed_messages_go_to_dlq(message: Message, case: str) -> None:
    receiver = AsyncMock(spec=ServiceBusReceiver)
    raw = received(message)
    if case == "bad_json":
        raw.body = [b"not-json"]
    elif case == "oversize":
        raw.body = [b" " * 2048, *raw.body]
    elif case in {"extra", "generation"}:
        body = json.loads(b"".join(raw.body))
        body[case] = True
        raw.body = [json.dumps(body).encode()]
    elif case == "id":
        raw.message_id = str(uuid4())
    else:
        raw.body_type = AmqpMessageBodyType.VALUE
    receiver.receive_messages.return_value = [raw]
    broker = ServiceBusBroker(AsyncMock(spec=ServiceBusSender), receiver)
    assert await broker.receive() is None
    receiver.dead_letter_message.assert_awaited_once_with(raw, reason="invalid_message")
    receiver.complete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_operation_and_lost_remote_lock(message: Message) -> None:
    sender = AsyncMock(spec=ServiceBusSender)
    sender.send_messages.side_effect = ServiceBusError("private details")
    receiver = AsyncMock(spec=ServiceBusReceiver)
    receiver.receive_messages.return_value = [received(message)]
    receiver.renew_message_lock.side_effect = MessageLockLostError()
    broker = ServiceBusBroker(sender, receiver)
    with pytest.raises(BrokerUnavailable) as failure:
        await broker.send(message)
    assert "private" not in str(failure.value)
    delivery = await broker.receive()
    assert delivery and delivery.message == message
    with pytest.raises(LeaseLost):
        await broker.renew(delivery)
    with pytest.raises(LeaseLost):
        await broker.acknowledge(delivery)
    receiver.complete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_azure_client_uses_managed_identity_and_closes_links() -> None:
    settings = Settings(
        app_env="test",
        broker_backend="service_bus",
        service_bus_namespace="demo-namespace",
        service_bus_queue="jobs",
    )
    with (
        patch(
            "integrateiq.infrastructure.service_bus.ManagedIdentityCredential"
        ) as identity,
        patch("integrateiq.infrastructure.service_bus.ServiceBusClient") as client,
    ):
        async with open_service_bus(settings):
            client.assert_called_once_with(
                "demo-namespace.servicebus.windows.net",
                credential=identity.return_value.__aenter__.return_value,
                retry_total=0,
            )
            client.return_value.get_queue_sender.assert_called_once_with("jobs")
            client.return_value.get_queue_receiver.assert_called_once_with(
                "jobs", receive_mode=ServiceBusReceiveMode.PEEK_LOCK, prefetch_count=0
            )
        client.return_value.__aexit__.assert_awaited_once()
        identity.return_value.__aexit__.assert_awaited_once()


def test_settings_separate_local_emulator_and_azure() -> None:
    with pytest.raises(ValidationError, match="emulator"):
        Settings(app_env="production", broker_backend="emulator")
    with pytest.raises(ValidationError, match="SERVICE_BUS_NAMESPACE"):
        Settings(
            app_env="test", broker_backend="service_bus", service_bus_namespace=None
        )
    with pytest.raises(ValidationError):
        Settings(
            app_env="test",
            broker_backend="service_bus",
            service_bus_namespace="https://bad.example",
        )
