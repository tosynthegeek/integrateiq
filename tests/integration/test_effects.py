import asyncio
import sys
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fake_destination import ORDER, STEP, FakeDestination
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from workflow_helpers import Sessions, fixture, submit

from integrateiq.infrastructure.local_broker import LocalBroker, LocalJob
from integrateiq.modules.executions import effects, service, writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.models import (
    BusinessEffect,
    Execution,
    Outbox,
    StepAttempt,
)
from integrateiq.modules.executions.service import Claim, Result
from integrateiq.modules.identity.seed import demo_id
from integrateiq.workers.consumer import consume_next
from integrateiq.workers.publisher import publish_next

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
def partner(tmp_path: Path) -> FakeDestination:
    return FakeDestination(tmp_path / "orders")


async def process(
    sessions: Sessions,
    partner: FakeDestination,
    intent: Intent = ORDER,
    *,
    final: bool = True,
) -> bool:
    async def write(claim: Claim) -> Result:
        return await writes.execute(
            sessions, claim, STEP, partner.bind(intent), final=final
        )

    broker = LocalBroker(sessions)
    await publish_next(sessions, broker)
    return await consume_next(sessions, broker, uuid4(), write)


async def load(sessions: Sessions, execution_id: UUID) -> Execution:
    async with sessions() as db:
        return (
            await db.scalars(select(Execution).where(Execution.id == execution_id))
        ).one()


async def recover(sessions: Sessions, *, deadline: bool = False) -> None:
    async with sessions.begin() as db:
        query = update(Execution).values(lease_expires_at=func.now())
        if deadline:
            query = query.values(deadline_at=func.now())
        await db.execute(query)
        await db.execute(update(LocalJob).values(available_at=func.now()))
        assert await service.recover(db) == 1


async def test_duplicate_events_share_one_intent_and_conflicting_data_is_refused(
    client: AsyncClient, sessions: Sessions, partner: FakeDestination
) -> None:
    first = await submit(client, sessions)
    workflow_id = (await load(sessions, first.execution_id)).workflow_id

    async def new_event(key: str) -> UUID:
        response = await client.post(
            f"/api/v1/workflows/{workflow_id}/executions",
            headers={"Idempotency-Key": key},
            json=fixture()["event"],
        )
        assert response.status_code == 202
        return UUID(response.json()["execution_id"])

    second = await new_event("different-event")
    assert first.execution_id != second
    assert all(
        await asyncio.gather(process(sessions, partner), process(sessions, partner))
    )
    assert len(partner.sends) == len(partner.records) == 1
    async with sessions() as db:
        effect = (await db.scalars(select(BusinessEffect))).one()
        assert effect.status == "confirmed" and effect.external_reference
        assert effect.request_hash == sha256(ORDER.content).digest()
        attempts = (await db.scalars(select(StepAttempt))).all()
        assert len(attempts) == 2
        assert {a.operation_key for a in attempts} == {effect.operation_key}
        assert {a.execution_id for a in attempts} == {first.execution_id, second}
        assert sum(a.kind == "write" for a in attempts) == 1

    duplicate = await new_event("later-event")
    await process(sessions, partner)
    assert (await load(sessions, duplicate)).status == "succeeded"
    conflict = await new_event("edited-event")
    await process(sessions, partner, replace(ORDER, content=b'{"amount":1}'))
    assert (await load(sessions, conflict)).failure_code == "effect_conflict"
    assert len(partner.sends) == 1
    history = await client.get(f"/api/v1/executions/{duplicate}")
    assert history.json()["steps"][0]["attempts"][0]["kind"] == "reuse"
    for private in (
        "order-42",
        "amount",
        "PO-",
        str(effect.operation_key),
        "request_hash",
    ):
        assert private not in history.text


async def test_process_death_after_apply_verifies_without_another_write(
    client: AsyncClient, sessions: Sessions, partner: FakeDestination
) -> None:
    msg = await submit(client, sessions, max_attempts=1)
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("crash_worker.py")),
        "after_write",
        str(partner.path),
    )
    assert await asyncio.wait_for(child.wait(), 30) == 42
    assert len(partner.records) == 1
    run = await load(sessions, msg.execution_id)
    assert run.status == "running" and run.verification_key
    await recover(sessions)
    for _ in range(3):
        await process(sessions, partner)
    assert partner.lookups == [run.verification_key]
    assert not partner.sends and len(partner.records) == 1
    recovered = await load(sessions, msg.execution_id)
    assert recovered.status == "succeeded" and recovered.verification_key is None
    async with sessions() as db:
        attempts = (
            await db.scalars(select(StepAttempt).order_by(StepAttempt.number))
        ).all()
        assert [(a.kind, a.status) for a in attempts] == [
            ("write", "interrupted"),
            ("verify", "succeeded"),
        ]
        assert {a.operation_key for a in attempts} == {run.verification_key}
        assert len({a.trace_id for a in attempts}) == 2


@pytest.mark.parametrize(
    "proof", ["match", "missing", "wrong_key", "wrong_content", "timeout"]
)
async def test_lost_reply_requires_positive_evidence_before_continuation(
    client: AsyncClient, sessions: Sessions, partner: FakeDestination, proof: str
) -> None:
    msg = await submit(client, sessions, max_attempts=1)
    send = partner.send

    async def lose_reply(intent: Intent, key: UUID, trace: UUID) -> None:
        async with sessions.begin() as db:
            # The intent is committed and execution/effect locks have been released.
            attempt = (await db.scalars(select(StepAttempt))).one()
            effect = (
                await db.scalars(select(BusinessEffect).with_for_update(nowait=True))
            ).one()
            run = (
                await db.scalars(select(Execution).with_for_update(nowait=True))
            ).one()
            assert (
                run.verification_key
                == effect.operation_key
                == attempt.operation_key
                == key
            )
            assert attempt.status == "running" and attempt.trace_id == trace
        if proof != "missing":
            await send(intent, key, trace)
        raise TimeoutError

    with patch.object(partner, "send", side_effect=lose_reply):
        await process(sessions, partner, final=False)
    pending = await load(sessions, msg.execution_id)
    assert pending.verification_key and pending.status == "pending"
    if proof == "wrong_content":
        partner.path.write_text('["order-42","00","ref"]')
    if proof == "wrong_key":
        wrong = replace(partner.records[0], business_key="another-order")
        with patch.object(partner, "lookup", return_value=wrong):
            await process(sessions, partner, final=False)
    elif proof == "timeout":
        with patch.object(partner, "lookup", side_effect=TimeoutError):
            await process(sessions, partner, final=False)
    else:
        await process(sessions, partner, final=False)
    run = await load(sessions, msg.execution_id)
    assert len(partner.sends) <= 1 and run.retry_count == 0
    async with sessions.begin() as db:
        effect = (await db.scalars(select(BusinessEffect))).one()
        if proof == "match":
            assert run.status == "pending" and run.generation == 3
            assert effect.status == "confirmed" and run.verification_key is None
        else:
            assert run.status == "outcome_unknown" and run.generation == 2
            assert effect.status == "unresolved"
            assert await service.recover(db) == 0
            assert not await db.scalar(select(Outbox).where(Outbox.generation == 3))


async def test_proven_unsent_retry_uses_original_key(
    client: AsyncClient, sessions: Sessions, partner: FakeDestination
) -> None:
    msg = await submit(client, sessions, max_attempts=2)
    with patch.object(partner, "send", side_effect=writes.NotSent) as send:
        await process(sessions, partner)
    first_key = send.call_args.args[1]
    run = await load(sessions, msg.execution_id)
    assert run.status == "retry_wait" and run.verification_key is None
    async with sessions.begin() as db:
        later = func.now() + timedelta(minutes=5)
        await db.execute(update(Execution).values(next_attempt_at=later))
        await db.execute(
            update(Outbox).where(Outbox.generation == 2).values(due_at=later)
        )
    # A distinct event arriving during backoff cannot claim the scheduled retry.
    duplicate = await submit(client, sessions)
    await process(sessions, partner)
    assert (
        await load(sessions, duplicate.execution_id)
    ).failure_code == "effect_retry_pending"
    assert not partner.sends
    async with sessions.begin() as db:
        await db.execute(
            update(Execution)
            .where(Execution.id == msg.execution_id)
            .values(next_attempt_at=func.now())
        )
        await db.execute(
            update(Outbox).where(Outbox.generation == 2).values(due_at=func.now())
        )
    await process(sessions, partner)
    assert partner.sends == [first_key]
    assert (await load(sessions, msg.execution_id)).status == "succeeded"
    assert len(partner.records) == 1


async def test_denied_write_requires_approval_on_original_execution(
    client: AsyncClient, sessions: Sessions, partner: FakeDestination
) -> None:
    first = await submit(client, sessions)
    with patch.object(partner, "send", side_effect=writes.AccessDenied):
        await process(sessions, partner)
    run = await load(sessions, first.execution_id)
    assert run.status == "failed" and run.failure_code == "write_access_denied"
    assert run.verification_key is None and run.next_attempt_at is None
    assert not await process(sessions, partner)
    duplicate = await submit(client, sessions)
    await process(sessions, partner)
    assert (
        await load(sessions, duplicate.execution_id)
    ).failure_code == "effect_retry_pending"
    assert not partner.sends and not partner.lookups


@pytest.mark.parametrize(
    "error", [writes.NotSent, writes.Rejected, writes.AccessDenied]
)
async def test_terminal_refusal_or_exhaustion_blocks_later_sends(
    client: AsyncClient,
    sessions: Sessions,
    partner: FakeDestination,
    error: type[Exception],
) -> None:
    msg = await submit(client, sessions, max_attempts=1)
    with patch.object(partner, "send", side_effect=error):
        await process(sessions, partner)
    run = await load(sessions, msg.execution_id)
    assert run.status == "failed" and not run.next_attempt_at
    other = await submit(client, sessions)
    await process(sessions, partner)
    assert (await load(sessions, other.execution_id)).failure_code == "write_rejected"
    assert not partner.sends and not partner.lookups


@pytest.mark.parametrize("case", ["deadline", "different_effect", "verify_crash"])
async def test_interrupted_write_never_authorizes_new_send_or_stale_result(
    client: AsyncClient, sessions: Sessions, partner: FakeDestination, case: str
) -> None:
    msg = await submit(client, sessions)
    async with sessions.begin() as db:
        claim = await service.claim(db, msg, uuid4())
        assert claim
    result = await writes.execute(sessions, claim, STEP, partner.bind(ORDER))
    await recover(sessions, deadline=case == "deadline")
    with pytest.raises(service.OwnershipLost):
        async with sessions.begin() as db:
            await service.finish(db, claim, result)
    if case == "different_effect":
        for _ in range(2):
            await process(sessions, partner, replace(ORDER, business_key="other"))
    if case == "verify_crash":
        async with sessions.begin() as db:
            row = (await db.scalars(select(Outbox).where(Outbox.generation == 2))).one()
            fresh = replace(msg, generation=2, message_id=row.id, due_at=row.due_at)
            verify = await service.claim(db, fresh, uuid4())
            assert verify
        await writes.execute(sessions, verify, STEP, partner.bind(ORDER))
        await recover(sessions)
    run = await load(sessions, msg.execution_id)
    assert run.status == "outcome_unknown" and run.verification_key
    assert len(partner.sends) == len(partner.records) == 1
    async with sessions.begin() as db:
        assert await service.recover(db) == 0
        assert (await db.scalars(select(BusinessEffect))).one().status == "unresolved"


async def test_scope_separates_tenants_destinations_operations_and_keys(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    async with sessions.begin() as db:
        run = await db.get(
            Execution, (msg.organization_id, msg.execution_id), with_for_update=True
        )
        assert run
        keys = set()
        for intent in [
            ORDER,
            replace(ORDER, destination_id=uuid4()),
            replace(ORDER, operation="void_order"),
            replace(ORDER, business_key="order-43"),
        ]:
            effect, kind = await effects.reserve(db, run, STEP.step_id, intent)
            assert kind == "write"
            keys.add(effect.operation_key)
        south = Execution(organization_id=demo_id("south"), id=uuid4())
        effect, kind = await effects.reserve(db, south, STEP.step_id, ORDER)
        assert kind == "write" and len(keys) == 4 and effect.operation_key not in keys
        run.verification_key = effect.operation_key
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


async def test_effect_confirmation_and_next_dispatch_rollback_together(
    client: AsyncClient,
    sessions: Sessions,
    partner: FakeDestination,
) -> None:
    msg = await submit(client, sessions)
    async with sessions.begin() as db:
        claim = await service.claim(db, msg, uuid4())
        assert claim
    result = await writes.execute(
        sessions, claim, STEP, partner.bind(ORDER), final=False
    )
    with pytest.raises(IntegrityError):
        async with sessions.begin() as db:
            await service.finish(db, claim, result)
            db.add(
                Outbox(
                    organization_id=msg.organization_id,
                    execution_id=msg.execution_id,
                    generation=2,
                    message_type=service.REQUESTED,
                )
            )
    async with sessions() as db:
        assert (await db.scalars(select(BusinessEffect))).one().status == "unresolved"
        assert (await db.scalars(select(StepAttempt))).one().status == "running"
    await recover(sessions)
    for _ in range(2):
        await process(sessions, partner)
    assert len(partner.records) == 1 and len(partner.lookups) == 1
    assert (await load(sessions, msg.execution_id)).status == "succeeded"


async def test_cancel_closes_proven_unsent_reservation(
    client: AsyncClient, sessions: Sessions, partner: FakeDestination
) -> None:
    message = await submit(client, sessions)
    with patch.object(partner, "send", side_effect=writes.NotSent):
        await process(sessions, partner)
    result = await client.post(f"/api/v1/executions/{message.execution_id}/cancel")
    assert result.status_code == 202 and result.json()["status"] == "cancelled"
    async with sessions() as db:
        assert await db.scalar(select(BusinessEffect.status)) == "rejected"
    assert not partner.records
