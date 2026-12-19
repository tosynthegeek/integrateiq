"""Delivery contract shared by the publisher and execution worker."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True)
class Message:
    organization_id: UUID
    message_id: UUID
    execution_id: UUID
    generation: int
    message_type: str
    due_at: datetime


@dataclass(frozen=True)
class Delivery:
    message: Message
    token: UUID
    delivery_count: int
    expires_at: datetime
    traceparent: str | None = None


class LeaseLost(Exception):
    """The delivery expired or has already been settled."""


class BrokerUnavailable(Exception):
    """An operation failed without a confirmed result from the broker."""


class DeadLetterReason(StrEnum):
    INVALID_MESSAGE = "invalid_message"
    UNSUPPORTED_MESSAGE = "unsupported_message"
    DELIVERY_LIMIT = "delivery_limit"


class Broker(Protocol):
    async def send(self, message: Message) -> None: ...

    async def receive(self) -> Delivery | None: ...

    async def renew(self, delivery: Delivery) -> Delivery: ...

    async def acknowledge(self, delivery: Delivery) -> None: ...

    async def dead_letter(
        self, delivery: Delivery, reason: DeadLetterReason
    ) -> None: ...
