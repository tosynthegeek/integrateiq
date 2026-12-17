"""Execution transitions. Callers commit each transition in a short transaction."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from random import uniform
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.infrastructure.broker import Message
from integrateiq.modules.executions import progress
from integrateiq.modules.executions.models import Execution, Outbox
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.workflows.models import WorkflowVersion
from integrateiq.modules.workflows.schemas import RetryPolicy

REQUESTED = "execution.requested"
LEASE = timedelta(seconds=30)
RUN_BUDGET = timedelta(hours=1)


class OwnershipLost(Exception):
    """Roll back all changes made using this execution lease."""


class Outcome(StrEnum):
    CONTINUE = "continue"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    RETRY_SAFE = "retry_safe"
    UNKNOWN = "outcome_unknown"


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    retry_after: timedelta = timedelta(0)
    error_code: str | None = None
    step: progress.StepResult | None = None


@dataclass(frozen=True)
class Claim:
    message: Message
    owner: UUID
    token: int
    workflow_id: UUID
    workflow_version: int
    trigger_event_id: UUID
    deadline: datetime


def dispatch(session: AsyncSession, run: Execution, due_at: datetime) -> None:
    session.add(
        Outbox(
            organization_id=run.organization_id,
            execution_id=run.id,
            generation=run.generation,
            message_type=REQUESTED,
            due_at=due_at,
        )
    )


async def _clock(session: AsyncSession) -> datetime:
    # Transaction time can predate a wait on the execution row.
    return (await session.execute(select(func.clock_timestamp()))).scalar_one()


async def claim(session: AsyncSession, message: Message, owner: UUID) -> Claim | None:
    if message.message_type != REQUESTED:
        return None
    # The broker can deliver before the publisher commits published_at.
    row = (
        await session.execute(
            select(Execution, Organization.status)
            .join(Outbox)
            .join(Organization, Organization.id == Execution.organization_id)
            .where(
                Execution.organization_id == message.organization_id,
                Execution.id == message.execution_id,
                Execution.generation == message.generation,
                Execution.status.in_(("pending", "retry_wait")),
                Outbox.generation == Execution.generation,
                Outbox.id == message.message_id,
                Outbox.message_type == REQUESTED,
                Outbox.due_at <= func.now(),
            )
            .with_for_update(of=Execution)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        return None
    run, organization_status = row
    if organization_status != "active":
        _fail(run, "organization_disabled")
        return None
    now = await _clock(session)
    if run.next_attempt_at and run.next_attempt_at > now:
        return None
    deadline = run.deadline_at or now + RUN_BUDGET
    if deadline <= now:
        _fail(run, "deadline_exceeded")
        return None
    run.status = "running"
    run.next_attempt_at = None
    run.deadline_at = deadline
    run.lease_owner = owner
    run.lease_expires_at = min(now + LEASE, deadline)
    run.fencing_token += 1
    return Claim(
        message,
        owner,
        run.fencing_token,
        run.workflow_id,
        run.workflow_version,
        run.trigger_event_id,
        deadline,
    )


async def owned(session: AsyncSession, lease: Claim) -> tuple[Execution, datetime]:
    """Lock and recheck the current owner before saving any execution progress."""
    msg = lease.message
    run = await session.get(
        Execution,
        (msg.organization_id, msg.execution_id),
        with_for_update=True,
        populate_existing=True,
    )
    now = await _clock(session)
    if (
        run is None
        or run.status != "running"
        or run.generation != msg.generation
        or run.lease_owner != lease.owner
        or run.fencing_token != lease.token
        or run.lease_expires_at is None
        or run.lease_expires_at <= now
    ):
        raise OwnershipLost
    return run, now


async def renew(session: AsyncSession, lease: Claim) -> None:
    run, now = await owned(session, lease)
    assert run.deadline_at is not None
    run.lease_expires_at = min(now + LEASE, run.deadline_at)


def _release(run: Execution) -> None:
    run.lease_owner = None
    run.lease_expires_at = None
    run.next_attempt_at = None


def _fail(run: Execution, code: str) -> None:
    _release(run)
    run.status = "failed"
    run.failure_code = code


def retry_delay(policy: RetryPolicy, retries: int, retry_after: timedelta) -> timedelta:
    seconds = min(policy.initial_delay_seconds * 2**retries, policy.max_delay_seconds)
    delay = uniform(seconds / 2, seconds) if policy.jitter else seconds
    return max(timedelta(seconds=delay), retry_after)


async def finish(session: AsyncSession, lease: Claim, result: Result) -> None:
    run, now = await owned(session, lease)
    await _transition(session, run, now, result)
    if result.step:
        await progress.record(session, run, result.step, now, result.error_code)


async def _transition(
    session: AsyncSession, run: Execution, now: datetime, result: Result
) -> None:
    if result.outcome == Outcome.CONTINUE:
        _release(run)
        run.status = "pending"
        run.generation += 1
        dispatch(session, run, now)
        return
    if result.outcome == Outcome.FAILED:
        _fail(run, result.error_code or "permanent")
        return
    if result.outcome in (Outcome.SUCCEEDED, Outcome.UNKNOWN):
        _release(run)
        run.status = result.outcome.value
        return
    if result.outcome != Outcome.RETRY_SAFE:
        raise ValueError("Unsupported outcome")

    version = await session.get(
        WorkflowVersion, (run.organization_id, run.workflow_id, run.workflow_version)
    )
    assert version is not None and run.deadline_at is not None
    policy = RetryPolicy.model_validate(version.definition["retry_policy"])
    # Delivery counts and retries of earlier steps do not consume this step's budget.
    attempt = result.step.number if result.step else run.retry_count + 1
    if attempt >= policy.max_attempts:
        _fail(run, "retries_exhausted")
        return
    delay = retry_delay(policy, attempt - 1, result.retry_after)
    if delay >= run.deadline_at - now:
        _fail(run, "deadline_exceeded")
        return

    _release(run)
    run.status = "retry_wait"
    run.retry_count += 1
    run.generation += 1
    run.next_attempt_at = now + delay
    dispatch(session, run, now + delay)


async def recover(session: AsyncSession, limit: int = 100) -> int:
    """Recover expired read executions and repair missing due retry dispatches."""
    has_dispatch = exists().where(
        Outbox.organization_id == Execution.organization_id,
        Outbox.execution_id == Execution.id,
        Outbox.generation == Execution.generation,
        Outbox.message_type == REQUESTED,
    )
    query = (
        select(Execution)
        .where(
            or_(
                Execution.lease_expires_at <= func.now(),
                and_(
                    Execution.status.in_(("pending", "retry_wait")),
                    Execution.deadline_at <= func.now(),
                ),
                and_(Execution.next_attempt_at <= func.now(), ~has_dispatch),
            )
        )
        .order_by(Execution.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    runs = (await session.scalars(query)).all()
    if not runs:
        return 0
    now = await _clock(session)
    await progress.interrupt(
        session, [(r.organization_id, r.id) for r in runs if r.status == "running"], now
    )
    for run in runs:
        if run.deadline_at and run.deadline_at <= now:
            _fail(run, "deadline_exceeded")
        elif run.status == "running":
            # Only read operations exist today. Future writes need reconciliation
            # of any in-flight intent before they can be dispatched again.
            _release(run)
            run.status = "pending"
            run.generation += 1
            dispatch(session, run, now)
        else:
            dispatch(session, run, now)
    return len(runs)
