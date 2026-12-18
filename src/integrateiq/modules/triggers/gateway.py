"""Run one registered read inline. The receipt is durable before partner I/O."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from integrateiq.infrastructure.broker import Message
from integrateiq.modules.executions import progress, runner, service
from integrateiq.modules.executions.models import Execution, StepAttempt, StepExecution
from integrateiq.modules.identity.auth import CurrentUser, Session
from integrateiq.modules.triggers import inputs
from integrateiq.modules.triggers.router import BodyBytes, Tenant
from integrateiq.modules.triggers.service import (
    Submission,
    SubmissionConflict,
    WorkflowUnavailable,
    accept,
)

router = APIRouter(prefix="/api/v1/gateway", tags=["gateway"])
DEADLINE_SECONDS = 5
PUBLIC_FIELDS = frozenset(
    {
        "payment_id",
        "amount_minor",
        "currency",
        "status",
        "PurchaseOrderID",
        "Reference",
        "Amount",
        "CurrencyCode",
    }
)


class Reply(BaseModel):
    execution_id: UUID
    workflow_version: int
    status: str
    trace_id: UUID | None
    error_code: str | None
    output: dict[str, Any] | None


async def _reply(db: Session, tenant: UUID, key: UUID, response: Response) -> Reply:
    run, output, trace = (
        await db.execute(
            select(Execution, StepExecution.output, StepAttempt.trace_id)
            .select_from(Execution)
            .outerjoin(StepExecution)
            .outerjoin(StepAttempt)
            .where(Execution.organization_id == tenant, Execution.id == key)
            .execution_options(populate_existing=True)
        )
    ).one()
    response.headers["Cache-Control"] = "no-store"
    if run.status == "running":
        response.status_code = 202
    elif run.failure_code in ("deadline_exceeded", "timeout"):
        response.status_code = 504
    elif run.status != "succeeded":
        response.status_code = 502
    return Reply(
        execution_id=run.id,
        workflow_version=run.workflow_version,
        status=run.status,
        trace_id=trace,
        error_code=run.failure_code,
        output={
            field: value for field, value in output.items() if field in PUBLIC_FIELDS
        }
        if run.status == "succeeded" and output
        else None,
    )


async def _timeout(db: Session, claim: service.Claim) -> None:
    msg = claim.message
    key = (msg.organization_id, msg.execution_id)
    run = await db.get(Execution, key, with_for_update=True, populate_existing=True)
    if not run or run.lease_owner != claim.owner or run.fencing_token != claim.token:
        return
    now = await service.database_time(db)
    await progress.interrupt(db, [key], now, code="deadline_exceeded")
    run.status = "failed"
    run.failure_code = "deadline_exceeded"
    run.lease_owner = run.lease_expires_at = None
    await service.terminal(db, run, now)


@router.post(
    "/{operation_id}",
    responses={202: {"model": Reply}, 502: {"model": Reply}, 504: {"model": Reply}},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def invoke(
    operation_id: UUID,
    request: Request,
    response: Response,
    raw: BodyBytes,
    tenant: Tenant,
    user: CurrentUser,
    session: Session,
    idempotency_key: Annotated[str, Header(pattern=inputs.KEY_PATTERN)],
    expected_version: Annotated[int | None, Header(gt=0, le=2147483647)] = None,
) -> Reply:
    if len(raw) > inputs.INLINE_LIMIT:
        raise HTTPException(413, "Gateway input exceeds 64 KiB")
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise HTTPException(422, "Expected one idempotency key")
    settings = request.app.state.settings
    try:
        event = inputs.decode(raw)
        run = await accept(
            session,
            settings,
            Submission(
                tenant,
                operation_id,
                f"{user.id}:{idempotency_key}",
                event,
                request.state.correlation_id,
                actor_id=user.id,
                expected_version=expected_version,
                gateway=True,
            ),
        )
    except WorkflowUnavailable:
        raise HTTPException(404, "Operation unavailable") from None
    except SubmissionConflict:
        raise HTTPException(409, "Operation or receipt conflict") from None
    except ValueError, RecursionError:
        raise HTTPException(422, "Invalid operation input") from None
    if run.status != "pending":
        return await _reply(session, tenant, run.id, response)

    now = await service.database_time(session)
    deadline = now + timedelta(seconds=DEADLINE_SECONDS)
    owner = uuid4()
    run.status = "running"
    run.lease_owner = owner
    # An abandoned inline call can only expire. The sweeper sees the deadline
    # at the same instant as the lease and can never dispatch a successor.
    run.deadline_at = run.lease_expires_at = deadline
    run.fencing_token = 1
    msg = Message(tenant, run.trigger_event_id, run.id, run.generation, "gateway", now)
    claim = service.Claim(
        msg,
        owner,
        1,
        operation_id,
        run.workflow_version,
        run.trigger_event_id,
        deadline,
    )
    stop = asyncio.get_running_loop().time() + DEADLINE_SECONDS
    await session.commit()
    try:
        async with asyncio.timeout_at(stop):
            result = await runner.execute(request.app.state.sessions, settings, claim)
        if result.outcome == service.Outcome.RETRY_SAFE:
            result = replace(result, outcome=service.Outcome.FAILED)
        await service.finish(session, claim, result)
    except TimeoutError, service.OwnershipLost:
        await session.rollback()
        await _timeout(session, claim)
    await session.commit()
    return await _reply(session, tenant, msg.execution_id, response)
