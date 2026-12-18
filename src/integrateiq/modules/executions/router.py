"""Redacted execution history and authorized recovery actions."""

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import exists, select, tuple_
from sqlalchemy.orm import defer

from integrateiq.connectors.http import TargetDenied
from integrateiq.modules.connections.service import MissingConnection
from integrateiq.modules.executions import recovery
from integrateiq.modules.executions.models import (
    Execution,
    StepAttempt,
    StepExecution,
    TriggerEvent,
)
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.incidents.models import Occurrence

router = APIRouter(prefix="/api/v1/executions", tags=["executions"])
Tenant = Annotated[UUID, Depends(tenant_access(Permission.VIEW_OPERATIONS))]
CancelTenant = Annotated[
    UUID, Depends(tenant_access(Permission.CANCEL_EXECUTION, write=True))
]
PreviewTenant = Annotated[UUID, Depends(tenant_access(Permission.REQUEST_RECOVERY))]
RecoveryTenant = Annotated[UUID, Depends(tenant_access(Permission.RECOVER, write=True))]
type Status = Literal[
    "cancelled",
    "pending",
    "running",
    "retry_wait",
    "failed",
    "succeeded",
    "outcome_unknown",
]


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workflow_id: UUID
    workflow_version: int
    status: Status
    created_at: datetime
    generation: int
    cancel_requested: bool
    replay_of: UUID | None
    retry_count: int
    next_attempt_at: datetime | None
    failure_code: str | None


class Attempt(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    number: int
    kind: str
    status: str
    trace_id: UUID
    external_reference: str | None = None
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
    partially_failed: bool
    correlation_id: UUID
    trigger: str
    steps: list[Step]


@router.get("")
async def executions(
    tenant: Tenant,
    session: Session,
    workflow_id: UUID | None = None,
    incident_id: UUID | None = None,
    status: Status | None = None,
    created_from: AwareDatetime | None = None,
    created_before: AwareDatetime | None = None,
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[Summary]:
    query = select(Execution).where(Execution.organization_id == tenant)
    if incident_id:
        query = query.where(
            exists().where(
                Occurrence.organization_id == tenant,
                Occurrence.incident_id == incident_id,
                Occurrence.execution_id == Execution.id,
            )
        )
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
            StepExecution.output["external_reference"].as_string(),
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
    run, correlation_id, trigger, _, _, _ = rows[0]
    steps: list[Step] = []
    for _, _, _, step, attempt, reference in rows:
        if step is None:
            continue
        if not steps or steps[-1].step_id != step.step_id:
            steps.append(Step.model_validate(step))
        if attempt is not None:
            item = Attempt.model_validate(attempt)
            # Only show the suffix of opaque ERP and accounting receipts.
            if (
                attempt.connector in ("soap", "postgresql")
                and attempt.status == "succeeded"
                and attempt.kind in ("write", "verify", "reuse")
                and reference
                and re.fullmatch(
                    r"[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
                    reference,
                )
            ):
                item.external_reference = "…" + reference[-6:]
            steps[-1].attempts.append(item)
    return Timeline(
        **Summary.model_validate(run).model_dump(),
        correlation_id=correlation_id,
        trigger=trigger,
        steps=steps,
        partially_failed=run.status == "failed"
        and any(
            attempt.kind in ("write", "verify", "reuse", "batch")
            and attempt.status == "succeeded"
            for step in steps
            for attempt in step.attempts
        ),
    )


async def _source(
    session: Session, tenant: UUID, execution_id: UUID, *, lock: bool
) -> Execution:
    run = await session.get(Execution, (tenant, execution_id), with_for_update=lock)
    if run is None:
        raise HTTPException(404, "Execution not found")
    return run


@router.post("/{execution_id}/cancel", status_code=202)
async def cancel(
    execution_id: UUID,
    tenant: CancelTenant,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> Summary:
    run = await _source(session, tenant, execution_id, lock=True)
    try:
        await recovery.cancel(session, run, user.id, request.state.correlation_id)
    except recovery.Conflict:
        raise HTTPException(409, "Execution is already terminal") from None
    await session.commit()
    return Summary.model_validate(run)


@router.get("/{execution_id}/replay-preview")
async def preview(
    execution_id: UUID,
    tenant: PreviewTenant,
    session: Session,
    request: Request,
    mode: recovery.Mode,
    target_version: Annotated[int, Query(ge=1, le=2147483647)],
) -> recovery.Review:
    source = await _source(session, tenant, execution_id, lock=False)
    try:
        return await recovery.review(
            session,
            source,
            request.app.state.settings,
            mode,
            target_version,
            lock=False,
        )
    except (
        recovery.Conflict,
        MissingConnection,
        TargetDenied,
        ValueError,
        OSError,
        RecursionError,
    ):
        raise HTTPException(409, "Recovery preconditions not met") from None


@router.post("/{execution_id}/replay", status_code=202)
async def replay(
    execution_id: UUID,
    tenant: RecoveryTenant,
    user: CurrentUser,
    session: Session,
    request: Request,
    body: recovery.Command,
) -> Summary:
    source = await _source(session, tenant, execution_id, lock=True)
    try:
        run = await recovery.authorize(
            session,
            source,
            request.app.state.settings,
            body,
            user.id,
            request.state.correlation_id,
        )
    except (
        recovery.Conflict,
        MissingConnection,
        TargetDenied,
        ValueError,
        OSError,
        RecursionError,
    ):
        raise HTTPException(409, "Recovery preconditions not met") from None
    await session.commit()
    return Summary.model_validate(run)
