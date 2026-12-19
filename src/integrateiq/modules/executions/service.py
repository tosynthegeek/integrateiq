"""Execution transitions. Callers commit each transition in a short transaction."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from random import uniform
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.broker import Message
from integrateiq.modules.executions import progress
from integrateiq.modules.executions.checkpoints import Advance
from integrateiq.modules.executions.models import Execution, Outbox
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.incidents import service as incidents
from integrateiq.modules.workflows.models import WorkflowVersion
from integrateiq.modules.workflows.schemas import RetryPolicy

REQUESTED = "execution.requested"
LEASE = timedelta(seconds=30)
RUN_BUDGET = timedelta(hours=1)


class OwnershipLost(Exception):
    """Roll back all changes made using this execution lease."""


class Outcome(StrEnum):
    CANCELLED = "cancelled"
    CONTINUE = "continue"
    VERIFY = "verify"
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
    advance: Advance | None = None


@dataclass(frozen=True)
class Claim:
    message: Message
    owner: UUID
    token: int
    workflow_id: UUID
    workflow_version: int
    trigger_event_id: UUID
    deadline: datetime
    verification_key: UUID | None = None


def dispatch(session: AsyncSession, run: Execution, due_at: datetime) -> None:
    session.add(
        Outbox(
            organization_id=run.organization_id,
            execution_id=run.id,
            generation=run.generation,
            message_type=REQUESTED,
            traceparent=telemetry.parent(),
            due_at=due_at,
        )
    )


async def database_time(session: AsyncSession) -> datetime:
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
    now = await database_time(session)
    if organization_status != "active":
        _stop(run, "organization_disabled")
        await terminal(session, run, now)
        return None
    if run.next_attempt_at and run.next_attempt_at > now:
        return None
    deadline = run.deadline_at or now + RUN_BUDGET
    if deadline <= now:
        _stop(run, "deadline_exceeded")
        await terminal(session, run, now)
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
        run.verification_key,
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
    now = await database_time(session)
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


def _stop(run: Execution, code: str) -> None:
    _fail(run, code)
    if run.verification_key:
        run.status = "outcome_unknown"


def cancel_at_boundary(run: Execution) -> None:
    _release(run)
    if run.verification_key:
        run.status = "outcome_unknown"
        run.failure_code = "cancelled_during_verification"
    else:
        run.status = "cancelled"
        run.failure_code = None


def retry_delay(policy: RetryPolicy, retries: int, retry_after: timedelta) -> timedelta:
    seconds = min(policy.initial_delay_seconds * 2**retries, policy.max_delay_seconds)
    delay = uniform(seconds / 2, seconds) if policy.jitter else seconds
    return max(timedelta(seconds=delay), retry_after)


async def terminal(
    session: AsyncSession,
    run: Execution,
    now: datetime,
    step: progress.StepResult | None = None,
) -> None:
    if run.status in ("succeeded", "cancelled", "failed", "outcome_unknown"):
        run.finished_at = now
        if run.status in ("failed", "outcome_unknown"):
            signature = await incidents.failure(
                session,
                run,
                step.step_id if step else None,
                step.connector if step else None,
            )
            await incidents.record(session, signature, run)


async def finish(session: AsyncSession, lease: Claim, result: Result) -> None:
    run, now = await owned(session, lease)
    if result.advance is not None:
        if not result.step or result.outcome not in (
            Outcome.CONTINUE,
            Outcome.SUCCEEDED,
        ):
            raise ValueError("Checkpoint requires a confirmed batch")
        if not await result.advance.save(
            session, run.organization_id, run.workflow_id, result.step.step_id
        ):
            result = Result(
                Outcome.FAILED,
                error_code="checkpoint_changed",
                step=replace(result.step, output=None),
            )
    if result.outcome == Outcome.VERIFY and (
        not run.verification_key
        or not result.step
        or not result.step.number
        or lease.verification_key is not None
    ):
        raise ValueError("Verification requires a new write attempt")
    if run.verification_key and not (result.step and result.step.number):
        # A missing adapter or invalid snapshot cannot resolve an outstanding write.
        _stop(run, result.error_code or "verification_unavailable")
        await terminal(session, run, now, result.step)
        return
    if run.cancel_requested:
        # Keep the in-flight attempt and its proof, but never dispatch a successor.
        # Known results settle the effect below before the transaction commits.
        _release(run)
        run.status = "cancelled"
        if result.outcome in (Outcome.VERIFY, Outcome.UNKNOWN):
            run.status = "outcome_unknown"
            run.failure_code = result.error_code
    else:
        await _transition(session, run, now, result)
    if result.step:
        await progress.record(
            session,
            run,
            result.step,
            now,
            result.error_code,
            uncertain=result.outcome in (Outcome.UNKNOWN, Outcome.VERIFY),
        )
    await terminal(session, run, now, result.step)


async def _transition(
    session: AsyncSession, run: Execution, now: datetime, result: Result
) -> None:
    if result.outcome in (Outcome.CONTINUE, Outcome.VERIFY):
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
        run.failure_code = result.error_code
        return
    if result.outcome != Outcome.RETRY_SAFE:
        raise ValueError("Unsupported outcome")

    policy = await retry_policy(session, run)
    assert run.deadline_at is not None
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


async def retry_policy(session: AsyncSession, run: Execution) -> RetryPolicy:
    version = await session.get(
        WorkflowVersion, (run.organization_id, run.workflow_id, run.workflow_version)
    )
    assert version is not None
    return RetryPolicy.model_validate(version.definition["retry_policy"])


async def recover(session: AsyncSession, limit: int = 100) -> int:
    """Requeue reads, preserve verification-only work and repair retry dispatches."""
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
    now = await database_time(session)
    interrupted_verifications = await progress.interrupt(
        session, [(r.organization_id, r.id) for r in runs if r.status == "running"], now
    )
    failures: list[tuple[incidents.Signature, Execution]] = []
    for run in runs:
        if run.cancel_requested:
            cancel_at_boundary(run)
        elif run.deadline_at and run.deadline_at <= now:
            _stop(run, "deadline_exceeded")
        elif (run.organization_id, run.id) in interrupted_verifications:
            _stop(run, "verification_interrupted")
        elif run.status == "running":
            # A committed write intent keeps its verification key across redelivery.
            _release(run)
            run.status = "pending"
            run.generation += 1
            dispatch(session, run, now)
        else:
            dispatch(session, run, now)
        if run.status in ("cancelled", "failed", "outcome_unknown"):
            run.finished_at = now
            if run.status != "cancelled":
                failures.append((await incidents.failure(session, run), run))
    # Concurrent sweeps lock disjoint executions but may share incident groups.
    for signature, run in sorted(failures, key=lambda pair: repr(pair[0])):
        await incidents.record(session, signature, run)
    return len(runs)
