"""Azure Service Bus adapter for the reference-only execution queue."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from uuid import UUID

from azure.core.exceptions import AzureError
from azure.identity.aio import ManagedIdentityCredential
from azure.servicebus import (
    ServiceBusMessage,
    ServiceBusReceivedMessage,
    ServiceBusReceiveMode,
)
from azure.servicebus.aio import ServiceBusClient, ServiceBusReceiver, ServiceBusSender
from azure.servicebus.amqp import AmqpMessageBodyType
from azure.servicebus.exceptions import (
    MessageAlreadySettled,
    MessageLockLostError,
    MessageNotFoundError,
)
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.broker import (
    BrokerUnavailable,
    DeadLetterReason,
    Delivery,
    LeaseLost,
    Message,
)

# Microsoft's public emulator placeholder. Never use a real key on this transport.
EMULATOR_CONNECTION = (
    "Endpoint=sb://127.0.0.1;SharedAccessKeyName=RootManageSharedAccessKey;"
    "SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
)


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    organization_id: UUID
    message_id: UUID
    execution_id: UUID
    generation: int = Field(ge=1, le=2147483647)
    message_type: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    due_at: AwareDatetime

    @property
    def transport_id(self) -> str:
        return f"{self.organization_id}:{self.message_id}"


def encode(message: Message) -> ServiceBusMessage:
    envelope = _Envelope.model_validate(asdict(message))
    due = message.due_at.astimezone(UTC)
    return ServiceBusMessage(
        envelope.model_dump_json().encode(),
        message_id=envelope.transport_id,
        content_type="application/json",
        application_properties={"traceparent": parent}
        if (parent := telemetry.parent())
        else None,
        scheduled_enqueue_time_utc=due if due > datetime.now(UTC) else None,
    )


def decode(raw: ServiceBusReceivedMessage) -> Message:
    if raw.body_type != AmqpMessageBodyType.DATA:
        raise ValueError("Expected a data message")
    body = bytearray()
    for part in raw.body:
        if not isinstance(part, bytes) or len(body) + len(part) > 2048:
            raise ValueError("Invalid envelope size or type")
        body.extend(part)
    envelope = _Envelope.model_validate_json(body)
    if raw.message_id != envelope.transport_id:
        raise ValueError("Mismatched message ID")
    return Message(**envelope.model_dump())


@asynccontextmanager
async def _operation() -> AsyncIterator[None]:
    try:
        async with asyncio.timeout(15):
            yield
    except MessageLockLostError, MessageAlreadySettled, MessageNotFoundError:
        raise LeaseLost from None
    except AzureError, OSError:
        raise BrokerUnavailable from None


class ServiceBusBroker:
    def __init__(self, sender: ServiceBusSender, receiver: ServiceBusReceiver) -> None:
        self._sender = sender
        self._receiver = receiver
        # The SDK settles the original object on the receiving link.
        self._locks: dict[UUID, tuple[Delivery, ServiceBusReceivedMessage]] = {}
        self._sending = asyncio.Lock()
        self._receiving = asyncio.Lock()

    async def send(self, message: Message) -> None:
        async with self._sending, _operation():
            await self._sender.send_messages(encode(message), timeout=10)

    async def receive(self) -> Delivery | None:
        async with self._receiving, _operation():
            now = datetime.now(UTC)
            self._locks = {
                token: item
                for token, item in self._locks.items()
                if item[0].expires_at > now
            }
            batch = await self._receiver.receive_messages(
                max_message_count=1, max_wait_time=1
            )
            if not batch:
                return None
            raw = batch[0]
            expiry = raw.locked_until_utc
            if not raw.lock_token or not expiry or expiry <= datetime.now(UTC):
                raise LeaseLost
            try:
                message = decode(raw)
            except ValueError:
                await self._receiver.dead_letter_message(
                    raw, reason=DeadLetterReason.INVALID_MESSAGE.value
                )
                return None
            token = UUID(str(raw.lock_token))
            props = raw.application_properties or {}
            parent = props.get(b"traceparent") or props.get("traceparent")
            if isinstance(parent, bytes):
                parent = parent.decode("ascii", "replace")
            delivery = Delivery(
                message,
                token,
                (raw.delivery_count or 0) + 1,
                expiry,
                parent if isinstance(parent, str) and len(parent) == 55 else None,
            )
            self._locks[token] = delivery, raw
            return delivery

    @asynccontextmanager
    async def _locked(
        self, delivery: Delivery
    ) -> AsyncIterator[ServiceBusReceivedMessage]:
        async with self._receiving:
            item = self._locks.get(delivery.token)
            if item is None or item[0].message != delivery.message:
                raise LeaseLost
            try:
                if item[0].expires_at <= datetime.now(UTC):
                    raise LeaseLost
                async with _operation():
                    yield item[1]
            except LeaseLost:
                # A remote lock can be lost before its advertised expiry.
                del self._locks[delivery.token]
                raise

    async def renew(self, delivery: Delivery) -> Delivery:
        async with self._locked(delivery) as raw:
            expiry = await self._receiver.renew_message_lock(raw, timeout=10)
            renewed = replace(delivery, expires_at=expiry)
            self._locks[delivery.token] = renewed, raw
            return renewed

    async def acknowledge(self, delivery: Delivery) -> None:
        async with self._locked(delivery) as raw:
            await self._receiver.complete_message(raw)
            del self._locks[delivery.token]

    async def dead_letter(self, delivery: Delivery, reason: DeadLetterReason) -> None:
        async with self._locked(delivery) as raw:
            await self._receiver.dead_letter_message(raw, reason=reason.value)
            del self._locks[delivery.token]


@asynccontextmanager
async def open_client(settings: Settings) -> AsyncIterator[ServiceBusClient]:
    async with AsyncExitStack() as stack:
        if settings.broker_backend == "emulator":
            client = ServiceBusClient.from_connection_string(
                EMULATOR_CONNECTION, retry_total=0
            )
        elif (
            settings.broker_backend == "service_bus" and settings.service_bus_namespace
        ):
            credential = await stack.enter_async_context(
                ManagedIdentityCredential(
                    client_id=str(settings.azure.client_id) if settings.azure else None
                )
            )
            client = ServiceBusClient(
                f"{settings.service_bus_namespace}.servicebus.windows.net",
                credential=credential,
                retry_total=0,
            )
        else:
            raise ValueError("Service Bus backend required")
        await stack.enter_async_context(client)
        yield client


@asynccontextmanager
async def open_service_bus(settings: Settings) -> AsyncIterator[ServiceBusBroker]:
    async with open_client(settings) as client:
        yield ServiceBusBroker(
            client.get_queue_sender(settings.service_bus_queue),
            client.get_queue_receiver(
                settings.service_bus_queue,
                receive_mode=ServiceBusReceiveMode.PEEK_LOCK,
                prefetch_count=0,
            ),
        )
