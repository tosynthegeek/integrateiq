"""Step checkpoints and attempt evidence under the owning execution lock."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.executions.models import Execution, StepAttempt, StepExecution


@dataclass(frozen=True)
class StepResult:
    step_id: str
    position: int
    number: int = 0
    http_status: int | None = None
    output: dict[str, Any] | None = None
    skipped: bool = False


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
    session: AsyncSession, run: Execution, step: StepResult, now: datetime, limit: int
) -> tuple[int, UUID] | None:
    row = await _step(session, run, step)
    if row.attempt_count >= limit:
        return None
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
        attempt.status = "failed" if error else "succeeded"
    row.error_code = error
    row.output = step.output
    row.status = run.status if error else ("skipped" if step.skipped else "succeeded")


async def interrupt(
    session: AsyncSession, keys: list[tuple[UUID, UUID]], now: datetime
) -> None:
    if not keys:
        return
    await session.execute(
        update(StepAttempt)
        .where(
            tuple_(StepAttempt.organization_id, StepAttempt.execution_id).in_(keys),
            StepAttempt.status == "running",
        )
        .values(status="interrupted", finished_at=now, error_code="lease_expired")
    )
    await session.execute(
        update(StepExecution)
        .where(
            tuple_(StepExecution.organization_id, StepExecution.execution_id).in_(keys),
            StepExecution.status == "running",
        )
        .values(status="interrupted", error_code="lease_expired")
    )
