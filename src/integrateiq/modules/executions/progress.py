"""Step checkpoints and attempt evidence under the owning execution lock."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.executions import effects
from integrateiq.modules.executions.models import Execution, StepAttempt, StepExecution


class CancellationRequested(Exception):
    """Roll back any reservation if cancellation won the intent lock."""


@dataclass(frozen=True)
class StepResult:
    step_id: str
    position: int
    number: int = 0
    http_status: int | None = None
    output: dict[str, Any] | None = None
    skipped: bool = False
    external_reference: str | None = None
    connector: str | None = None


async def _step(
    session: AsyncSession, run: Execution, step: StepResult
) -> StepExecution:
    row = await session.get(StepExecution, (run.organization_id, run.id, step.step_id))
    if row is None:
        row = StepExecution(
            organization_id=run.organization_id,
            execution_id=run.id,
            step_id=step.step_id,
            position=step.position,
            attempt_count=0,
        )
        session.add(row)
    return row


async def begin(
    session: AsyncSession,
    run: Execution,
    step: StepResult,
    now: datetime,
    limit: int,
    *,
    kind: str = "read",
    operation_key: UUID | None = None,
) -> tuple[int, UUID] | None:
    if run.cancel_requested:
        raise CancellationRequested
    if run.verification_key and (
        kind not in ("verify", "reuse") or operation_key != run.verification_key
    ):
        raise ValueError("Only verification of the pending effect is allowed")
    row = await _step(session, run, step)
    if row.attempt_count >= limit and kind in ("read", "batch", "write"):
        return None
    run.verification_key = operation_key
    row.attempt_count += 1
    row.status = "running"
    row.error_code = None
    await session.flush()
    trace_id = uuid4()
    session.add(
        StepAttempt(
            organization_id=run.organization_id,
            execution_id=run.id,
            step_id=row.step_id,
            number=row.attempt_count,
            kind=kind,
            connector=step.connector,
            operation_key=operation_key,
            fencing_token=run.fencing_token,
            trace_id=trace_id,
            status="running",
            started_at=now,
        )
    )
    return row.attempt_count, trace_id


async def record(
    session: AsyncSession,
    run: Execution,
    step: StepResult,
    now: datetime,
    error: str | None,
    *,
    uncertain: bool = False,
) -> None:
    row = await _step(session, run, step)
    if step.number:
        attempt = await session.get(
            StepAttempt, (run.organization_id, run.id, step.step_id, step.number)
        )
        if (
            not attempt
            or attempt.status != "running"
            or attempt.fencing_token != run.fencing_token
            or row.attempt_count != step.number
        ):
            raise ValueError("Attempt does not belong to this execution lease")
        attempt.finished_at = now
        attempt.http_status = step.http_status
        attempt.error_code = error
        attempt.status = (
            "outcome_unknown" if uncertain else ("failed" if error else "succeeded")
        )
        if attempt.operation_key:
            await effects.settle(session, run, attempt, step.external_reference)
    row.error_code = error
    row.output = step.output
    if uncertain:
        row.status = "outcome_unknown"
    else:
        row.status = (
            ("failed" if run.status == "cancelled" else run.status)
            if error
            else ("skipped" if step.skipped else "succeeded")
        )


async def interrupt(
    session: AsyncSession,
    keys: list[tuple[UUID, UUID]],
    now: datetime,
    *,
    code: str = "lease_expired",
) -> set[tuple[UUID, UUID]]:
    """Return interrupted verifications so recovery cannot loop on them."""
    if not keys:
        return set()
    interrupted = await session.execute(
        update(StepAttempt)
        .where(
            tuple_(StepAttempt.organization_id, StepAttempt.execution_id).in_(keys),
            StepAttempt.status == "running",
        )
        .values(status="interrupted", finished_at=now, error_code=code)
        .returning(
            StepAttempt.organization_id, StepAttempt.execution_id, StepAttempt.kind
        )
    )
    await session.execute(
        update(StepExecution)
        .where(
            tuple_(StepExecution.organization_id, StepExecution.execution_id).in_(keys),
            StepExecution.status == "running",
        )
        .values(status="interrupted", error_code=code)
    )
    return {
        (org, execution) for org, execution, kind in interrupted if kind == "verify"
    }
