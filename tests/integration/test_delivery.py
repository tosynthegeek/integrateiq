import asyncio
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from workflow_helpers import FIRST, fixture, save, setup_draft

from integrateiq.infrastructure.broker import DeadLetterReason, LeaseLost, Message
from integrateiq.infrastructure.local_broker import LocalBroker, LocalJob
from integrateiq.modules.executions.models import Execution, Outbox
from integrateiq.modules.identity.seed import demo_id
from integrateiq.workers.publisher import claim_next, mark_published, publish_next

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
type Sessions = async_sessionmaker[AsyncSession]


@pytest_asyncio.fixture
async def sessions(session: AsyncSession) -> AsyncIterator[Sessions]:
    # This module owns a disposable database. Each test polls its entire queue.
    factory = async_sessionmaker(session.bind)
    yield factory
    async with factory.begin() as db:
        await db.execute(delete(LocalJob))
        await db.execute(delete(Outbox))


async def submit(client: AsyncClient, sessions: Sessions) -> Message:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    response = await client.post(
        url + "/executions",
        headers={"Idempotency-Key": "order-42"},
        json=fixture()["event"],
    )
    assert response.status_code == 202
    execution_id = UUID(response.json()["execution_id"])
    async with sessions() as db:
        row = (
            await db.scalars(
                select(Outbox).where(
                    Outbox.organization_id == demo_id("north"),
                    Outbox.execution_id == execution_id,
                )
            )
        ).one()
        return Message(
            row.organization_id,
            row.id,
            execution_id,
            1,
            "execution.requested",
            row.due_at,
        )


async def expire_claim(sessions: Sessions, message: Message) -> None:
    async with sessions.begin() as db:
        await db.execute(
            update(Outbox)
            .where(
                Outbox.organization_id == message.organization_id,
                Outbox.id == message.message_id,
            )
            .values(claim_expires_at=func.now())
        )


async def expire_delivery(sessions: Sessions, message: Message) -> None:
    async with sessions.begin() as db:
        await db.execute(
            update(LocalJob)
            .where(
                LocalJob.organization_id == message.organization_id,
                LocalJob.message_id == message.message_id,
            )
            .values(available_at=func.now())
        )


@pytest.mark.parametrize("stage", ["before_send", "after_send", "after_receive"])
async def test_process_crash(
    client: AsyncClient, sessions: Sessions, stage: str
) -> None:
    message = await submit(client, sessions)
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(Path(__file__).with_name("crash_worker.py")), stage
    )
    assert await asyncio.wait_for(process.wait(), timeout=30) == 42
    broker = LocalBroker(sessions)
    key = message.organization_id, message.message_id
    async with sessions() as db:
        entry = await db.get(Outbox, key)
        assert entry and entry.attempts == 1
        assert (entry.published_at is not None) == (stage == "after_receive")
        job = await db.get(LocalJob, key)
        assert (job is None) == (stage == "before_send")
    assert not await publish_next(sessions, broker)
    if stage == "after_receive":
        assert await broker.receive() is None
        await expire_delivery(sessions, message)
    else:
        await expire_claim(sessions, message)
        assert await publish_next(sessions, broker)
    delivery = await broker.receive()
    assert delivery and delivery.message == message
    assert delivery.delivery_count == (2 if stage == "after_receive" else 1)
    await broker.acknowledge(delivery)
    assert await broker.receive() is None
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(LocalJob)) == 1
        entry = await db.get(Outbox, key)
        assert entry and entry.published_at and entry.claim_expires_at is None
        assert entry.attempts == (1 if stage == "after_receive" else 2)
        execution = await db.get(
            Execution, (message.organization_id, message.execution_id)
        )
        assert execution and execution.status == "pending" and execution.generation == 1


async def test_concurrent_publish_and_receive(
    client: AsyncClient, sessions: Sessions
) -> None:
    message = await submit(client, sessions)
    broker = LocalBroker(sessions)
    published = await asyncio.gather(
        *(publish_next(sessions, broker) for _ in range(6))
    )
    assert sum(published) == 1
    deliveries = await asyncio.gather(*(broker.receive() for _ in range(6)))
    (delivery,) = [d for d in deliveries if d is not None]
    assert delivery.message == message and delivery.delivery_count == 1
    await broker.send(message)
    assert await broker.receive() is None
    await broker.acknowledge(delivery)
    await broker.send(message)
    assert await broker.receive() is None
    with pytest.raises(LeaseLost):
        await broker.acknowledge(delivery)


async def test_skip_locked_rows(client: AsyncClient, sessions: Sessions) -> None:
    first = await submit(client, sessions)
    second = await submit(client, sessions)
    broker = LocalBroker(sessions)
    key = first.organization_id, first.message_id
    async with sessions.begin() as db, asyncio.timeout(5):
        await db.get(Outbox, key, with_for_update=True)
        assert await publish_next(sessions, broker)
        assert not await publish_next(sessions, broker)
    assert await publish_next(sessions, broker)
    async with sessions.begin() as db, asyncio.timeout(5):
        await db.get(LocalJob, key, with_for_update=True)
        delivery = await broker.receive()
        assert delivery and delivery.message == second
        assert await broker.receive() is None
    delivery = await broker.receive()
    assert delivery and delivery.message == first


async def test_late_publisher_cannot_confirm_after_takeover(
    client: AsyncClient, sessions: Sessions
) -> None:
    message = await submit(client, sessions)
    broker = LocalBroker(sessions)
    old = await claim_next(sessions)
    assert old and old.message == message
    await expire_claim(sessions, message)
    assert not await mark_published(sessions, old)
    current = await claim_next(sessions)
    assert current and current.attempt == 2 and current.message == old.message
    await broker.send(old.message)
    delivery = await broker.receive()
    assert delivery
    await broker.acknowledge(delivery)
    assert not await mark_published(sessions, old)
    await broker.send(current.message)
    assert await mark_published(sessions, current)
    assert not await mark_published(sessions, current)
    assert await broker.receive() is None


async def test_lease_renewal_expiry_and_redelivery(
    client: AsyncClient, sessions: Sessions
) -> None:
    message = await submit(client, sessions)
    broker = LocalBroker(sessions)
    assert await publish_next(sessions, broker)
    original = await broker.receive()
    assert original
    renewed = await broker.renew(original)
    assert renewed.expires_at > original.expires_at
    assert renewed.token == original.token
    await expire_delivery(sessions, message)
    with pytest.raises(LeaseLost):
        await broker.renew(renewed)
    with pytest.raises(LeaseLost):
        await broker.acknowledge(original)
    retry = await broker.receive()
    assert retry and retry.message == message and retry.delivery_count == 2
    assert retry.token != original.token
    with pytest.raises(LeaseLost):
        await broker.acknowledge(original)
    with pytest.raises(LeaseLost):
        await broker.dead_letter(original, DeadLetterReason.INVALID_MESSAGE)
    await broker.acknowledge(retry)


async def test_dead_letters_and_transport_limit(
    client: AsyncClient, sessions: Sessions
) -> None:
    first = await submit(client, sessions)
    broker = LocalBroker(sessions, max_deliveries=1)
    assert await publish_next(sessions, broker)
    assert await broker.receive()
    await expire_delivery(sessions, first)
    second = await submit(client, sessions)
    assert await publish_next(sessions, broker)
    delivery = await broker.receive()
    assert delivery and delivery.message == second
    await broker.dead_letter(delivery, DeadLetterReason.UNSUPPORTED_MESSAGE)
    await broker.send(first)
    await broker.send(second)
    assert await broker.receive() is None
    async with sessions() as db:
        for message, reason in [
            (first, "delivery_limit"),
            (second, "unsupported_message"),
        ]:
            job = await db.get(LocalJob, (message.organization_id, message.message_id))
            assert job and job.dead_letter_reason == reason
            assert job.lease_token is None and job.settled_at is not None


async def test_delayed_publication_and_delivery(
    client: AsyncClient, sessions: Sessions
) -> None:
    message = await submit(client, sessions)
    later = replace(message, due_at=message.due_at + timedelta(hours=1))
    async with sessions.begin() as db:
        entry = await db.get(Outbox, (message.organization_id, message.message_id))
        assert entry
        entry.due_at = later.due_at
    broker = LocalBroker(sessions)
    assert not await publish_next(sessions, broker)
    await broker.send(later)
    assert await broker.receive() is None
    with pytest.raises(ValueError, match="Conflicting"):
        await broker.send(message)


async def test_tenant_and_delivery_identity_are_enforced(
    client: AsyncClient, sessions: Sessions
) -> None:
    message = await submit(client, sessions)
    broker = LocalBroker(sessions)
    foreign = replace(message, organization_id=demo_id("south"))
    with pytest.raises(IntegrityError):
        await broker.send(foreign)
    assert await publish_next(sessions, broker)
    delivery = await broker.receive()
    assert delivery
    for altered in [
        replace(delivery, message=foreign),
        replace(delivery, message=replace(message, generation=2)),
        replace(delivery, token=uuid4()),
    ]:
        with pytest.raises(LeaseLost):
            await broker.acknowledge(altered)
    await broker.acknowledge(delivery)


async def test_database_clock_recovers_timed_out_send_and_expired_lease(
    client: AsyncClient, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    from integrateiq.workers import publisher

    class SlowBroker(LocalBroker):
        async def send(self, message: Message) -> None:
            await asyncio.Event().wait()

    message = await submit(client, sessions)
    short = timedelta(milliseconds=100)
    with monkeypatch.context() as patch:
        patch.setattr(publisher, "CLAIM_DURATION", short)
        patch.setattr(publisher, "SEND_TIMEOUT", 0.01)
        with pytest.raises(TimeoutError):
            await publish_next(sessions, SlowBroker(sessions))

    # Let PostgreSQL's clock advance naturally for both kinds of lease.
    broker = LocalBroker(sessions)
    async with asyncio.timeout(5):
        while not await publish_next(sessions, broker):
            await asyncio.sleep(0.02)
        first = await LocalBroker(sessions, lease=short).receive()
        assert first and first.message == message
        while (retry := await broker.receive()) is None:
            await asyncio.sleep(0.02)
    assert retry.message == message and retry.token != first.token
    await broker.acknowledge(retry)
