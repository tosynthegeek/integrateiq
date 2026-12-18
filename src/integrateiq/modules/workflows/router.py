from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import defer

from integrateiq.connectors.batch import Identifier
from integrateiq.connectors.http import TargetDenied
from integrateiq.modules.connections.service import MissingConnection
from integrateiq.modules.executions.checkpoints import Checkpoint, Quarantine
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.mapping.rules import Name
from integrateiq.modules.triggers.models import Schedule
from integrateiq.modules.workflows import service
from integrateiq.modules.workflows.models import Workflow, WorkflowVersion
from integrateiq.modules.workflows.schemas import (
    CheckpointStatus,
    CreateWorkflow,
    Definition,
    Detail,
    DryRun,
    PreviewStep,
    Published,
    PublishedSummary,
    QuarantinedRow,
    Revision,
    SaveDraft,
    ScheduleStatus,
    Summary,
    VersionSummary,
)

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"])
Tenant = Annotated[UUID, Depends(tenant_access(Permission.PUBLISH))]
WriteTenant = Annotated[UUID, Depends(tenant_access(Permission.PUBLISH, write=True))]
Limit = Annotated[int, Query(ge=1, le=100)]


async def _load(
    session: Session,
    tenant: UUID,
    workflow_id: UUID,
    expected: int | None = None,
    *,
    lock: bool = False,
) -> Workflow:
    workflow = await session.get(Workflow, (tenant, workflow_id), with_for_update=lock)
    if workflow is None:
        raise HTTPException(404, "Workflow not found")
    if expected is not None and workflow.draft_revision != expected:
        raise HTTPException(409, "Draft revision changed")
    return workflow


async def _validate(
    session: Session,
    workflow: Workflow,
    request: Request,
    definition: Definition | None = None,
    *,
    lock: bool = False,
) -> Definition:
    if definition is None:
        if workflow.draft is None:
            raise HTTPException(409, "Save a draft first")
        definition = Definition.model_validate(workflow.draft)
    try:
        await service.validate_connections(
            session, workflow, definition, request.app.state.settings, lock=lock
        )
    except MissingConnection, TargetDenied:
        raise HTTPException(
            422, "Connection revision unavailable or not approved"
        ) from None
    return definition


@router.post("", status_code=201)
async def create(
    body: CreateWorkflow,
    tenant: WriteTenant,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> Detail:
    workflow = await service.create(
        session, tenant, body.name, user.id, request.state.correlation_id
    )
    await session.commit()
    return Detail.model_validate(workflow)


@router.get("")
async def workflows(
    tenant: Tenant, session: Session, after: UUID | None = None, limit: Limit = 50
) -> list[Summary]:
    query = (
        select(Workflow)
        .options(defer(Workflow.draft))
        .where(Workflow.organization_id == tenant)
        .order_by(Workflow.id)
        .limit(limit)
    )
    if after:
        query = query.where(Workflow.id > after)
    return [Summary.model_validate(row) for row in await session.scalars(query)]


@router.get("/published")
async def published_workflows(
    tenant: Annotated[UUID, Depends(tenant_access(Permission.VIEW_OPERATIONS))],
    session: Session,
    after: UUID | None = None,
    limit: Limit = 50,
) -> list[PublishedSummary]:
    # Operators and viewers can identify runs without access to draft definitions.
    query = (
        select(
            Workflow.id,
            Workflow.name,
            WorkflowVersion.version,
            (
                ~func.jsonb_path_exists(
                    cast(WorkflowVersion.definition, JSONB),
                    cast('$.steps[*] ? (@.operation.type != "http")', JSONPATH),
                )
            ).label("payment_only"),
            WorkflowVersion.definition["trigger"]["type"].as_string().label("trigger"),
        )
        .join(WorkflowVersion)
        .where(
            Workflow.organization_id == tenant,
            WorkflowVersion.version == Workflow.published_version,
        )
        .order_by(Workflow.id)
        .limit(limit)
    )
    if after:
        query = query.where(Workflow.id > after)
    return [
        PublishedSummary.model_validate(row)
        for row in (await session.execute(query)).mappings()
    ]


@router.get("/{workflow_id}")
async def inspect_workflow(
    workflow_id: UUID, tenant: Tenant, session: Session
) -> Detail:
    return Detail.model_validate(await _load(session, tenant, workflow_id))


@router.get("/{workflow_id}/checkpoints/{step_id}")
async def checkpoint_status(
    workflow_id: UUID,
    step_id: Name,
    source: Literal["sync_customers", "import_shipments"],
    partition: Identifier,
    tenant: Tenant,
    session: Session,
) -> CheckpointStatus:
    saved = await session.get(
        Checkpoint, (tenant, workflow_id, step_id, source, partition)
    )
    if saved is None:
        raise HTTPException(404, "Checkpoint not found")
    return CheckpointStatus(
        revision=saved.revision,
        watermark=saved.watermark,
        has_more=saved.snapshot is not None,
        updated_at=saved.updated_at,
    )


@router.get("/{workflow_id}/quarantine")
async def quarantined_rows(
    workflow_id: UUID,
    tenant: Tenant,
    session: Session,
    after: UUID | None = None,
    limit: Limit = 50,
) -> list[QuarantinedRow]:
    await _load(session, tenant, workflow_id)
    query = (
        select(Quarantine)
        .where(
            Quarantine.organization_id == tenant, Quarantine.workflow_id == workflow_id
        )
        .order_by(Quarantine.id)
        .limit(limit)
    )
    if after:
        query = query.where(Quarantine.id > after)
    return [QuarantinedRow.model_validate(row) for row in await session.scalars(query)]


@router.get("/{workflow_id}/schedule")
async def schedule_status(
    workflow_id: UUID,
    tenant: Annotated[UUID, Depends(tenant_access(Permission.VIEW_OPERATIONS))],
    session: Session,
) -> ScheduleStatus:
    timer = await session.get(Schedule, (tenant, workflow_id))
    if timer is None:
        raise HTTPException(404, "Schedule not found")
    return ScheduleStatus.model_validate(timer)


@router.put("/{workflow_id}/draft")
async def save(
    workflow_id: UUID,
    body: SaveDraft,
    tenant: WriteTenant,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> Detail:
    workflow = await _load(
        session, tenant, workflow_id, body.expected_revision, lock=True
    )
    await _validate(session, workflow, request, body.definition, lock=True)
    service.save_draft(
        session, workflow, body.definition, user.id, request.state.correlation_id
    )
    await session.commit()
    return Detail.model_validate(workflow)


@router.post("/{workflow_id}/validate")
async def validate(
    workflow_id: UUID,
    body: Revision,
    tenant: Tenant,
    session: Session,
    request: Request,
) -> dict[str, bool]:
    workflow = await _load(session, tenant, workflow_id, body.expected_revision)
    await _validate(session, workflow, request)
    return {"valid": True}


@router.post("/{workflow_id}/dry-run")
async def dry_run(
    workflow_id: UUID, body: DryRun, tenant: Tenant, session: Session, request: Request
) -> list[PreviewStep]:
    workflow = await _load(session, tenant, workflow_id, body.expected_revision)
    definition = await _validate(session, workflow, request)
    try:
        return service.preview(definition, body)
    except MappingError as error:
        raise HTTPException(
            422, f"Preview failed ({error.code}) at {error.field or 'input'}"
        ) from None


@router.post("/{workflow_id}/publish")
async def publish(
    workflow_id: UUID,
    body: Revision,
    tenant: WriteTenant,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> Published:
    workflow = await _load(
        session, tenant, workflow_id, body.expected_revision, lock=True
    )
    definition = await _validate(session, workflow, request, lock=True)
    version = await service.publish(
        session, workflow, definition, user.id, request.state.correlation_id
    )
    await session.commit()
    return Published.model_validate(version)


@router.get("/{workflow_id}/versions")
async def versions(
    workflow_id: UUID,
    tenant: Tenant,
    session: Session,
    limit: Limit = 50,
    before: Annotated[int | None, Query(gt=0, le=2147483647)] = None,
) -> list[VersionSummary]:
    if (
        await session.get(
            Workflow, (tenant, workflow_id), options=[defer(Workflow.draft)]
        )
        is None
    ):
        raise HTTPException(404, "Workflow not found")
    query = (
        select(WorkflowVersion)
        .options(defer(WorkflowVersion.definition))
        .where(
            WorkflowVersion.organization_id == tenant,
            WorkflowVersion.workflow_id == workflow_id,
        )
        .order_by(WorkflowVersion.version.desc())
        .limit(limit)
    )
    if before:
        query = query.where(WorkflowVersion.version < before)
    return [VersionSummary.model_validate(row) for row in await session.scalars(query)]


@router.get("/{workflow_id}/versions/{version}")
async def inspect_version(
    workflow_id: UUID,
    version: Annotated[int, Path(ge=1, le=2147483647)],
    tenant: Tenant,
    session: Session,
) -> Published:
    record = await session.get(WorkflowVersion, (tenant, workflow_id, version))
    if record is None:
        raise HTTPException(404, "Workflow version not found")
    return Published.model_validate(record)
