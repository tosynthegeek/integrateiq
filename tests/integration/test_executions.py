import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from workflow_helpers import Sessions, submit

from integrateiq.infrastructure.broker import Delivery, LeaseLost, Message
from integrateiq.infrastructure.local_broker import LocalBroker, LocalJob
from integrateiq.modules.executions import service
from integrateiq.modules.executions.models import Execution, Outbox
from integrateiq.modules.executions.service import Claim, Outcome, OwnershipLost, Result
from integrateiq.modules.identity.seed import demo_id
from integrateiq.workers import consumer
from integrateiq.workers.publisher import publish_next

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
SUCCESS = Result(Outcome.SUCCEEDED)
RETRY = Result(Outcome.RETRY_SAFE)


async def acquire(sessions: Sessions, message: Message, owner: UUID) -> Claim | None:
    async with sessions.begin() as db:
        return await service.claim(db, message, owner)


async def sweep(sessions: Sessions) -> int:
    async with sessions.begin() as db:
        return await service.recover(db)


async def load(sessions: Sessions, message: Message) -> Execution:
    async with sessions() as db:
        run = await db.get(Execution, (message.organization_id, message.execution_id))
        assert run
        return run


async def expire(sessions: Sessions, message: Message) -> None:
    async with sessions.begin() as db:
        await db.execute(
            update(Execution)
            .where(
                Execution.organization_id == message.organization_id,
                Execution.id == message.execution_id,
            )
            .values(lease_expires_at=func.now())
        )


async def test_claim_race_and_fenced_commits(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    for invalid in [
        replace(msg, organization_id=demo_id("south")),
        replace(msg, generation=2),
        replace(msg, execution_id=uuid4()),
        replace(msg, message_id=uuid4()),
        replace(msg, message_type="unknown"),
    ]:
        assert await acquire(sessions, invalid, uuid4()) is None

    claims = await asyncio.gather(*(acquire(sessions, msg, uuid4()) for _ in range(8)))
    (owner,) = [claim for claim in claims if claim is not None]
    assert owner.token == 1 and owner.workflow_version == 1
    for stale in [
        replace(owner, owner=uuid4()),
        replace(owner, token=2),
        replace(owner, message=replace(msg, generation=2)),
        replace(owner, message=replace(msg, organization_id=demo_id("south"))),
    ]:
        with pytest.raises(OwnershipLost):
            async with sessions.begin() as db:
                await service.finish(db, stale, RETRY)
    async with sessions.begin() as db:
        await service.finish(db, owner, SUCCESS)
    with pytest.raises(OwnershipLost):
        async with sessions.begin() as db:
            await service.finish(db, owner, RETRY)
    assert await acquire(sessions, msg, uuid4()) is None
    assert (await load(sessions, msg)).status == "succeeded"


async def test_expired_owner_and_concurrent_sweeps(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    worker = uuid4()
    old = await acquire(sessions, msg, worker)
    assert old
    original = await load(sessions, msg)
    async with sessions.begin() as db:
        await service.renew(db, old)
    current = await load(sessions, msg)
    assert current.lease_expires_at and original.lease_expires_at
    assert current.lease_expires_at > original.lease_expires_at
    assert await sweep(sessions) == 0
    await expire(sessions, msg)
    with pytest.raises(OwnershipLost):
        async with sessions.begin() as db:
            await service.renew(db, old)
    with pytest.raises(OwnershipLost):
        async with sessions.begin() as db:
            await service.finish(db, old, SUCCESS)
    assert sum(await asyncio.gather(*(sweep(sessions) for _ in range(5)))) == 1
    recovered = await load(sessions, msg)
    assert recovered.status == "pending" and recovered.lease_owner is None
    assert recovered.generation == 2 and recovered.fencing_token == 1
    assert recovered.deadline_at == old.deadline and recovered.retry_count == 0
    assert await acquire(sessions, msg, worker) is None
    async with sessions() as db:
        dispatch = (
            await db.scalars(select(Outbox).where(Outbox.generation == 2))
        ).one()
        fresh = replace(
            msg, message_id=dispatch.id, generation=2, due_at=dispatch.due_at
        )
    new = await acquire(sessions, fresh, worker)
    assert new and new.token == 2 and new.deadline == old.deadline
    with pytest.raises(OwnershipLost):
        async with sessions.begin() as db:
            await service.finish(db, old, SUCCESS)
    async with sessions.begin() as db:
        await service.finish(db, new, SUCCESS)


async def test_retry_pins_policy_and_rejects_early_or_stale_delivery(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions, max_attempts=2)
    first = await acquire(sessions, msg, uuid4())
    assert first
    # A second version allows more attempts. The first execution keeps its budget.
    url = f"/api/v1/workflows/{first.workflow_id}"
    definition = (await client.get(url)).json()["draft"]
    definition["retry_policy"]["max_attempts"] = 5
    response = await client.put(
        url + "/draft", json={"expected_revision": 1, "definition": definition}
    )
    assert response.status_code == 200
    assert (
        await client.post(url + "/publish", json={"expected_revision": 2})
    ).status_code == 200
    async with sessions.begin() as db:
        before = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        await service.finish(
            db, first, Result(Outcome.RETRY_SAFE, timedelta(seconds=90))
        )
    run = await load(sessions, msg)
    assert run.next_attempt_at and run.next_attempt_at >= before + timedelta(seconds=90)
    assert run.status == "retry_wait" and run.retry_count == 1
    assert run.generation == 2 and run.lease_owner is None
    async with sessions() as db:
        entry = (await db.scalars(select(Outbox).where(Outbox.generation == 2))).one()
        assert entry.due_at == run.next_attempt_at and entry.id != msg.message_id
        retry = replace(msg, generation=2, message_id=entry.id, due_at=entry.due_at)
    assert await acquire(sessions, msg, uuid4()) is None
    assert await acquire(sessions, retry, uuid4()) is None
    assert await sweep(sessions) == 0
    async with sessions.begin() as db:
        await db.execute(update(Execution).values(next_attempt_at=func.now()))
        await db.execute(
            update(Outbox)
            .where(Outbox.id == retry.message_id)
            .values(due_at=func.now())
        )
    assert await sweep(sessions) == 0
    second = await acquire(sessions, retry, uuid4())
    assert second and second.token == 2
    async with sessions.begin() as db:
        await service.finish(db, second, RETRY)
    run = await load(sessions, msg)
    assert run.status == "failed" and run.failure_code == "retries_exhausted"
    assert run.next_attempt_at is None and run.generation == 2


async def test_missing_due_retry_repair(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    first = await acquire(sessions, msg, uuid4())
    assert first
    async with sessions.begin() as db:
        await service.finish(db, first, RETRY)
    async with sessions.begin() as db:
        await db.execute(delete(Outbox).where(Outbox.generation == 2))
        await db.execute(update(Execution).values(next_attempt_at=func.now()))
    assert await sweep(sessions) == 1
    assert await sweep(sessions) == 0
    async with sessions() as db:
        entry = (await db.scalars(select(Outbox).where(Outbox.generation == 2))).one()
        assert entry.execution_id == msg.execution_id and entry.published_at is None


async def test_retry_schedule_and_dispatch_roll_back_together(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    claim = await acquire(sessions, msg, uuid4())
    assert claim
    with pytest.raises(IntegrityError):
        async with sessions.begin() as db:
            await service.finish(db, claim, RETRY)
            # A conflicting dispatch forces the whole transaction to abort.
            db.add(
                Outbox(
                    organization_id=msg.organization_id,
                    execution_id=msg.execution_id,
                    generation=2,
                    message_type=msg.message_type,
                )
            )
    run = await load(sessions, msg)
    assert run.generation == 1 and run.status == "running" and run.retry_count == 0
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Outbox)) == 1


@pytest.mark.parametrize(
    ("result", "status", "reason"),
    [
        (SUCCESS, "succeeded", None),
        (Result(Outcome.FAILED), "failed", "permanent"),
        (Result(Outcome.UNKNOWN), "outcome_unknown", None),
        (Result(Outcome.RETRY_SAFE, timedelta(hours=2)), "failed", "deadline_exceeded"),
    ],
)
async def test_terminal_outcomes_have_no_continuation(
    client: AsyncClient,
    sessions: Sessions,
    result: Result,
    status: str,
    reason: str | None,
) -> None:
    msg = await submit(client, sessions)
    claim = await acquire(sessions, msg, uuid4())
    assert claim
    async with sessions.begin() as db:
        await service.finish(db, claim, result)
    run = await load(sessions, msg)
    assert run.status == status and run.failure_code == reason
    assert run.lease_owner is None and run.generation == 1
    assert await sweep(sessions) == 0


async def test_sweep_skips_locks_and_stops_at_deadline(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    assert await acquire(sessions, msg, uuid4())
    async with sessions.begin() as db:
        await db.execute(
            update(Execution).values(
                lease_expires_at=func.now(), deadline_at=func.now()
            )
        )
    async with sessions.begin() as db, asyncio.timeout(5):
        await db.get(
            Execution, (msg.organization_id, msg.execution_id), with_for_update=True
        )
        assert await sweep(sessions) == 0
    assert await sweep(sessions) == 1
    run = await load(sessions, msg)
    assert run.status == "failed" and run.failure_code == "deadline_exceeded"
    assert run.generation == 1 and run.lease_owner is None


async def test_consumer_renews_both_leases_and_commits_before_ack(
    client: AsyncClient, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    msg = await submit(client, sessions)
    monkeypatch.setattr(consumer, "RENEW_SECONDS", 0.02)
    broker = LocalBroker(sessions)
    assert await publish_next(sessions, broker)

    async def handle(claim: Claim) -> Result:
        assert claim.message == msg
        initial = await load(sessions, msg)
        assert initial.status == "running" and initial.lease_expires_at
        async with asyncio.timeout(5):
            while True:
                current = await load(sessions, msg)
                if (
                    current.lease_expires_at
                    and current.lease_expires_at > initial.lease_expires_at
                ):
                    break
                await asyncio.sleep(0.01)
        async with sessions() as db:
            job = await db.get(LocalJob, (msg.organization_id, msg.message_id))
            assert job and job.settled_at is None
        return RETRY

    class CheckingBroker(LocalBroker):
        renewals = 0

        async def renew(self, delivery: Delivery) -> Delivery:
            self.renewals += 1
            return await super().renew(delivery)

        async def acknowledge(self, delivery: Delivery) -> None:
            run = await load(sessions, msg)
            assert run.status == "retry_wait" and run.generation == 2
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(Outbox)) == 2
            await super().acknowledge(delivery)

    checking = CheckingBroker(sessions)
    assert await consumer.consume_next(sessions, checking, uuid4(), handle)
    assert checking.renewals >= 2
    assert not await consumer.consume_next(sessions, checking, uuid4(), handle)


async def test_redelivery_after_lost_ack_does_not_repeat_operation(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    calls = 0

    class LostAck(LocalBroker):
        async def acknowledge(self, delivery: Delivery) -> None:
            raise LeaseLost

    async def handle(claim: Claim) -> Result:
        nonlocal calls
        calls += 1
        return SUCCESS

    broker = LocalBroker(sessions)
    assert await publish_next(sessions, broker)
    with pytest.raises(LeaseLost):
        await consumer.consume_next(sessions, LostAck(sessions), uuid4(), handle)
    assert (await load(sessions, msg)).status == "succeeded"
    async with sessions.begin() as db:
        await db.execute(update(LocalJob).values(available_at=func.now()))
    assert await consumer.consume_next(sessions, broker, uuid4(), handle)
    assert await broker.receive() is None and calls == 1


async def test_heartbeat_loss_cancels_handler_and_sweep_recovers(
    client: AsyncClient, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    msg = await submit(client, sessions)
    monkeypatch.setattr(consumer, "RENEW_SECONDS", 0.02)
    stopped = asyncio.Event()

    async def blocked(claim: Claim) -> Result:
        try:
            await expire(sessions, msg)
            await asyncio.Event().wait()
            return SUCCESS
        finally:
            stopped.set()

    broker = LocalBroker(sessions)
    assert await publish_next(sessions, broker)
    with pytest.raises(OwnershipLost):
        async with asyncio.timeout(5):
            await consumer.consume_next(sessions, broker, uuid4(), blocked)
    assert stopped.is_set()
    async with sessions() as db:
        job = await db.get(LocalJob, (msg.organization_id, msg.message_id))
        assert job and job.settled_at is None
    assert await sweep(sessions) == 1
    assert await publish_next(sessions, broker)

    async def resume(claim: Claim) -> Result:
        assert claim.token == 2 and claim.message.generation == 2
        return SUCCESS

    assert await consumer.consume_next(sessions, broker, uuid4(), resume)
    assert (await load(sessions, msg)).status == "succeeded"
