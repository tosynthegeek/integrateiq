from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from integrateiq.core.config import Settings
from integrateiq.infrastructure import managed, telemetry
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.triggers import inputs, service

router = APIRouter(tags=["submissions"])
Tenant = Annotated[UUID, Depends(tenant_access(Permission.RUN_WORKFLOW, write=True))]


class Accepted(BaseModel):
    execution_id: UUID
    status: str
    workflow_version: int


async def read_body(request: Request) -> bytes:
    media_type = request.headers.get("content-type", "").partition(";")[0]
    if media_type.strip().lower() != "application/json":
        raise HTTPException(415, "Expected application/json")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > inputs.MAX_BODY_BYTES:
            raise HTTPException(413, "Input exceeds 1 MiB")
        body.extend(chunk)
    return bytes(body)


BodyBytes = Annotated[bytes, Depends(read_body)]


async def _submit(
    session: Session, settings: Settings, submission: service.Submission
) -> Accepted:
    try:
        execution = await service.accept(session, settings, submission)
        result = Accepted(
            execution_id=execution.id,
            status=execution.status,
            workflow_version=execution.workflow_version,
        )
        await session.commit()
        telemetry.count("submissions.accepted")
        return result
    except service.WorkflowUnavailable:
        raise HTTPException(404, "Workflow unavailable") from None
    except service.SubmissionConflict:
        raise HTTPException(
            409, "Submission conflicts with workflow or receipt"
        ) from None
    except MappingError, UnicodeError, RecursionError:
        raise HTTPException(422, "Invalid workflow input") from None
    except OSError, SQLAlchemyError, asyncpg.PostgresError, asyncpg.InterfaceError:
        raise HTTPException(503, "Submission unavailable") from None


@router.post(
    "/api/v1/workflows/{workflow_id}/executions",
    status_code=202,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def manual(
    workflow_id: UUID,
    request: Request,
    raw: BodyBytes,
    tenant: Tenant,
    user: CurrentUser,
    session: Session,
    idempotency_key: Annotated[str, Header(pattern=inputs.KEY_PATTERN)],
    expected_version: Annotated[int | None, Header(gt=0, le=2147483647)] = None,
) -> Accepted:
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise HTTPException(422, "Expected one idempotency key")
    try:
        event = inputs.decode(raw)
    except ValueError, RecursionError:
        raise HTTPException(422, "Invalid workflow input") from None
    return await _submit(
        session,
        request.app.state.settings,
        service.Submission(
            tenant,
            workflow_id,
            idempotency_key,
            event,
            request.state.correlation_id,
            actor_id=user.id,
            expected_version=expected_version,
        ),
    )


@router.post(
    "/webhooks/v1/{endpoint_id}",
    status_code=202,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": inputs.WebhookEvent.model_json_schema()}
            },
        }
    },
)
async def webhook(
    endpoint_id: UUID,
    request: Request,
    raw: BodyBytes,
    session: Session,
    x_webhook_timestamp: Annotated[str, Header()] = "",
    x_webhook_signature: Annotated[str, Header()] = "",
) -> Accepted:
    settings: Settings = request.app.state.settings
    try:
        endpoint = await managed.webhook(settings, endpoint_id)
    except OSError:
        raise HTTPException(503, "Webhook unavailable") from None
    if (
        endpoint is None
        or len(request.headers.getlist("x-webhook-timestamp")) != 1
        or len(request.headers.getlist("x-webhook-signature")) != 1
        or not inputs.valid_signature(
            endpoint_id, endpoint.secret, x_webhook_timestamp, x_webhook_signature, raw
        )
    ):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        event = inputs.WebhookEvent.model_validate(inputs.decode(raw))
    except ValueError, RecursionError:
        raise HTTPException(422, "Invalid webhook event") from None
    return await _submit(
        session,
        settings,
        service.Submission(
            endpoint.organization_id,
            endpoint.workflow_id,
            event.id,
            event.data,
            request.state.correlation_id,
            endpoint_id=endpoint_id,
            event_type=event.type,
        ),
    )
