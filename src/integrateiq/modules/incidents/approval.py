"""Create, review and dispatch immutable plans under tenant and evidence locks."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from integrateiq.connectors.base import TargetDenied
from integrateiq.modules.assistant.router import snapshot
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.connections.service import MissingConnection
from integrateiq.modules.executions import corrections, recovery, repairs, service
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.incidents.models import Incident, Occurrence
from integrateiq.modules.incidents.proposals import Proposal
from integrateiq.modules.incidents.router import Action, Read
from integrateiq.modules.workflows.models import Workflow

router = APIRouter(prefix="/api/v1/proposals", tags=["proposals"])
Propose = Annotated[
    UUID, Depends(tenant_access(Permission.REQUEST_RECOVERY, write=True))
]
Approve = Annotated[UUID, Depends(tenant_access(Permission.APPROVE, write=True))]
Apply = Annotated[UUID, Depends(tenant_access(Permission.APPLY, write=True))]
Number = Annotated[int, Query(ge=1, le=2147483647)]


class RequestPlan(Action):
    incident_id: UUID = Field(strict=False)
    occurrence: int = Field(ge=1, le=2147483647)
    diagnosis_id: UUID | None = Field(default=None, strict=False)
    replaces: UUID | None = Field(default=None, strict=False)
    fixtures: dict[str, Any] = Field(default_factory=dict, max_length=100)


class Citation(BaseModel):
    diagnosis_id: UUID
    category: str
    evidence_ids: list[str]


class Plan(BaseModel):
    citation: Citation | None = None
    base_version: int
    carried: list[str]
    start_step: str
    writes: list[recovery.Write]


class View(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    incident_id: UUID
    incident_revision: int
    occurrence: int
    revision: int
    kind: Literal["correction", "repair"]
    workflow_id: UUID
    target_version: int
    plan: Plan
    superseded: bool
    requested_by: UUID
    requested_at: datetime
    approved_by: UUID | None
    approved_at: datetime | None
    applied_by: UUID | None
    applied_at: datetime | None
    execution_id: UUID | None


def conflict() -> HTTPException:
    return HTTPException(
        409, "Recovery unavailable or stale. Review the incident and published version."
    )


async def _evidence(
    db: Session, tenant: UUID, key: UUID, number: int, revision: int
) -> tuple[Incident, Occurrence, int]:
    incident = await db.get(Incident, (tenant, key), with_for_update=True)
    link = await db.get(Occurrence, (tenant, key, number))
    if not incident or not link:
        raise HTTPException(404, "Occurrence not found")
    if incident.revision != revision or incident.status == "resolved":
        raise conflict()
    workflow = await db.get(
        Workflow, (tenant, incident.workflow_id), with_for_update={"read": True}
    )
    if not workflow:
        raise conflict()
    return incident, link, workflow.published_version


async def _plan(
    db: Session,
    request: Request,
    incident: Incident,
    link: Occurrence,
    version: int,
    fixtures: dict[str, Any] | None,
) -> tuple[dict[str, Any], corrections.Correction | None]:
    settings = request.app.state.settings
    try:
        if link.execution_id:
            correction = await corrections.prepare(
                db, settings, link, incident.workflow_id, version, fixtures
            )
            return correction.plan, correction
        if fixtures or version != incident.workflow_version:
            raise conflict()
        step, _ = await repairs.prepare(
            db, settings, link, incident.workflow_id, version
        )
        return {
            "base_version": version,
            "carried": [],
            "start_step": step.id,
            "writes": [
                {
                    "step_id": step.id,
                    "connection_id": str(step.connection_id),
                    "connection_revision": step.connection_revision,
                    "action": "restore_shipment"
                    if step.pin[2] == "sftp"
                    else "repair_customer",
                }
            ],
        }, None
    except (
        MissingConnection,
        TargetDenied,
        recovery.Conflict,
        ValueError,
        RecursionError,
        OSError,
    ):
        raise conflict() from None


async def _cite(
    db: Session,
    request: Request,
    incident: Incident,
    link: Occurrence,
    key: UUID,
    plan: dict[str, Any],
) -> None:
    settings = request.app.state.settings
    _, _, job = await snapshot(db, settings, incident.organization_id, incident.id)
    if (
        not job
        or job.id != key
        or job.status != "complete"
        or not job.result
        or job.occurrence != link.number
        or settings.ai_backend == "disabled"
    ):
        raise conflict()
    plan["citation"] = Citation(
        diagnosis_id=key,
        category=job.result["category"],
        evidence_ids=[entry["id"] for entry in job.result["citations"]],
    ).model_dump(mode="json")


async def _save(
    db: Session, row: Proposal, request: Request, user: CurrentUser, action: str
) -> View:
    await db.flush()
    db.add(
        AuditEvent(
            organization_id=row.organization_id,
            actor_id=user.id,
            entity_type="proposal",
            entity_id=row.id,
            action=f"proposal.{action}",
            changed_fields=[action + "_by", "revision"],
            correlation_id=request.state.correlation_id,
        )
    )
    await db.commit()
    return View.model_validate(row)


@router.get("")
async def history(
    tenant: Read, session: Session, incident_id: UUID, occurrence: Number
) -> list[View]:
    query = (
        select(Proposal)
        .filter_by(
            organization_id=tenant, incident_id=incident_id, occurrence=occurrence
        )
        .order_by(Proposal.superseded, Proposal.id.desc())
        .limit(20)
    )
    return [View.model_validate(row) for row in await session.scalars(query)]


@router.post("", status_code=201)
async def propose(
    body: RequestPlan,
    tenant: Propose,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> View:
    incident, link, version = await _evidence(
        session, tenant, body.incident_id, body.occurrence, body.expected_revision
    )
    previous = await session.scalar(
        select(Proposal)
        .filter_by(
            organization_id=tenant,
            incident_id=incident.id,
            occurrence=link.number,
            superseded=False,
        )
        .order_by(Proposal.id.desc())
        .limit(1)
    )
    if body.replaces and (not previous or previous.id != body.replaces):
        raise conflict()
    if previous and (
        previous.execution_id
        or (
            previous.incident_revision == incident.revision
            and previous.target_version == version
            and not body.replaces
        )
    ):
        raise conflict()
    plan, _ = await _plan(session, request, incident, link, version, body.fixtures)
    if body.diagnosis_id:
        await _cite(session, request, incident, link, body.diagnosis_id, plan)
    if previous:
        previous.superseded = True
        session.add(
            AuditEvent(
                organization_id=tenant,
                actor_id=user.id,
                entity_type="proposal",
                entity_id=previous.id,
                action="proposal.superseded",
                changed_fields=["superseded"],
                correlation_id=request.state.correlation_id,
            )
        )
        await session.flush()
    row = Proposal(
        organization_id=tenant,
        incident_id=incident.id,
        occurrence=link.number,
        incident_revision=incident.revision,
        workflow_id=incident.workflow_id,
        target_version=version,
        kind="correction" if link.execution_id else "repair",
        plan=plan,
        requested_by=user.id,
    )
    session.add(row)
    return await _save(session, row, request, user, "requested")


async def _check(
    session: Session,
    request: Request,
    tenant: UUID,
    key: UUID,
    body: Action,
    revision: int,
) -> tuple[Proposal, corrections.Correction | None]:
    # All changes for an occurrence take the incident lock before the proposal lock.
    row = await session.get(Proposal, (tenant, key))
    if not row:
        raise HTTPException(404, "Proposal not found")
    if row.revision != revision or body.expected_revision != revision:
        raise conflict()
    incident, link, version = await _evidence(
        session, tenant, row.incident_id, row.occurrence, row.incident_revision
    )
    await session.refresh(row, with_for_update=True)
    if row.superseded or row.revision != revision:
        raise conflict()
    if version != row.target_version or row.workflow_id != incident.workflow_id:
        raise conflict()
    plan, correction = await _plan(session, request, incident, link, version, None)
    if citation := row.plan.get("citation"):
        await _cite(
            session, request, incident, link, UUID(citation["diagnosis_id"]), plan
        )
    if plan != row.plan:
        raise conflict()
    return row, correction


@router.post("/{key}/approve")
async def approve(
    key: UUID,
    body: Action,
    tenant: Approve,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> View:
    row, _ = await _check(session, request, tenant, key, body, 1)
    row.approved_at = await service.database_time(session)
    row.revision = 2
    row.approved_by = user.id
    return await _save(session, row, request, user, "approved")


@router.post("/{key}/apply", status_code=202)
async def apply(
    key: UUID,
    body: Action,
    tenant: Apply,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> View:
    row, correction = await _check(session, request, tenant, key, body, 2)
    correlation = request.state.correlation_id
    if correction:
        run = await correction.enqueue(
            session, row.target_version, row.id, user.id, correlation
        )
    else:
        run = await repairs.enqueue(session, row, user.id, correlation)
    row.applied_at = await service.database_time(session)
    row.revision = 3
    row.applied_by = user.id
    row.execution_id = run.id
    return await _save(session, row, request, user, "applied")
