"""Read-only execution history. Never select trigger bodies or step outputs."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select, tuple_
from sqlalchemy.orm import defer

from integrateiq.modules.executions.models import (
    Execution,
    StepAttempt,
    StepExecution,
    TriggerEvent,
)
from integrateiq.modules.identity.auth import Session, tenant_access
from integrateiq.modules.identity.permissions import Permission

router = APIRouter(prefix="/api/v1/executions", tags=["executions"])
Tenant = Annotated[UUID, Depends(tenant_access(Permission.VIEW_OPERATIONS))]
type Status = Literal[
    "pending", "running", "retry_wait", "failed", "succeeded", "outcome_unknown"
]


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workflow_id: UUID
    workflow_version: int
    status: Status
    created_at: datetime
    retry_count: int
    next_attempt_at: datetime | None
    failure_code: str | None


class Attempt(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    number: int
    kind: str
    status: str
    trace_id: UUID
    http_status: int | None
    error_code: str | None
    started_at: datetime
    finished_at: datetime | None


class Step(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    step_id: str
    position: int
    status: str
    error_code: str | None
    attempts: list[Attempt] = Field(default_factory=list)


class Timeline(Summary):
    correlation_id: UUID
    trigger: str
    steps: list[Step]


@router.get("")
async def executions(
    tenant: Tenant,
    session: Session,
    workflow_id: UUID | None = None,
    status: Status | None = None,
    created_from: AwareDatetime | None = None,
    created_before: AwareDatetime | None = None,
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[Summary]:
    query = select(Execution).where(Execution.organization_id == tenant)
    if workflow_id:
        query = query.where(Execution.workflow_id == workflow_id)
    if status:
        query = query.where(Execution.status == status)
    if created_from:
        query = query.where(Execution.created_at >= created_from)
    if created_before:
        query = query.where(Execution.created_at < created_before)
    if after:
        cursor = await session.get(Execution, (tenant, after))
        if cursor is None:
            raise HTTPException(404, "Execution not found")
        query = query.where(
            tuple_(Execution.created_at, Execution.id)
            < tuple_(cursor.created_at, cursor.id)
        )
    query = query.order_by(Execution.created_at.desc(), Execution.id.desc()).limit(
        limit
    )
    return [Summary.model_validate(run) for run in await session.scalars(query)]


@router.get("/{execution_id}")
async def timeline(execution_id: UUID, tenant: Tenant, session: Session) -> Timeline:
    # A single statement keeps attempt and execution statuses on the same snapshot.
    query = (
        select(
            Execution,
            TriggerEvent.correlation_id,
            TriggerEvent.kind,
            StepExecution,
            StepAttempt,
        )
        .select_from(Execution)
        .join(TriggerEvent)
        .outerjoin(StepExecution)
        .outerjoin(StepAttempt)
        .options(defer(StepExecution.output))
        .where(Execution.organization_id == tenant, Execution.id == execution_id)
        .order_by(StepExecution.position, StepAttempt.number)
    )
    rows = (await session.execute(query)).all()
    if not rows:
        raise HTTPException(404, "Execution not found")
    run, correlation_id, trigger, _, _ = rows[0]
    steps: list[Step] = []
    for _, _, _, step, attempt in rows:
        if step is None:
            continue
        if not steps or steps[-1].step_id != step.step_id:
            steps.append(Step.model_validate(step))
        if attempt is not None:
            steps[-1].attempts.append(Attempt.model_validate(attempt))
    return Timeline(
        **Summary.model_validate(run).model_dump(),
        correlation_id=correlation_id,
        trigger=trigger,
        steps=steps,
    )
