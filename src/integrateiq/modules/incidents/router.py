"""Tenant-scoped incident triage. Resolution never changes source records."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert

from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.incidents import metrics, service
from integrateiq.modules.incidents.models import (
    Alert,
    AlertPolicy,
    Incident,
    Occurrence,
)

router = APIRouter(prefix="/api/v1", tags=["incidents"])
Read = Annotated[UUID, Depends(tenant_access(Permission.VIEW_OPERATIONS))]
Manage = Annotated[
    UUID, Depends(tenant_access(Permission.MANAGE_INCIDENTS, write=True))
]
Admin = Annotated[
    UUID, Depends(tenant_access(Permission.MANAGE_ORGANIZATION, write=True))
]
Limit = Annotated[int, Query(ge=1, le=100)]
type Status = Literal["open", "acknowledged", "resolved"]


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workflow_id: UUID
    workflow_version: int
    step_id: str | None
    connector: str | None
    category: str
    code: str
    severity: str
    status: Status
    revision: int
    occurrence_count: int
    first_seen_at: datetime
    last_seen_at: datetime
    last_alert_at: datetime | None


class Evidence(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    number: int
    seen_at: datetime
    execution_id: UUID | None
    generation: int | None
    run_id: UUID | None
    finding_number: int | None
    alert: service.Policy | None = None


class Detail(Summary):
    occurrences: list[Evidence]
    next_before: int | None


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=1, le=2147483647)


@router.get("/metrics/summary")
async def report(
    tenant: Read, session: Session, hours: Annotated[int, Query(ge=1, le=168)] = 24
) -> metrics.Summary:
    return await metrics.summary(session, tenant, hours)


@router.get("/incidents/alert-policy")
async def policy(tenant: Read, session: Session) -> service.Policy:
    return await service.policy(session, tenant)


@router.put("/incidents/alert-policy")
async def configure(
    body: service.Policy,
    tenant: Admin,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> service.Policy:
    fields = body.model_dump()
    await session.execute(
        insert(AlertPolicy)
        .values(organization_id=tenant, **fields)
        .on_conflict_do_update(index_elements=["organization_id"], set_=fields)
    )
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            entity_type="incident_policy",
            entity_id=tenant,
            action="incident_policy.updated",
            changed_fields=list(fields),
            correlation_id=request.state.correlation_id,
        )
    )
    await session.commit()
    return body


async def _get(
    session: Session, tenant: UUID, key: UUID, *, lock: bool = False
) -> Incident:
    row = await session.get(Incident, (tenant, key), with_for_update=lock)
    if row is None:
        raise HTTPException(404, "Incident not found")
    return row


@router.get("/incidents")
async def incidents(
    tenant: Read,
    session: Session,
    status: Status | None = None,
    workflow_id: UUID | None = None,
    alerted: bool = False,
    after: UUID | None = None,
    limit: Limit = 50,
) -> list[Summary]:
    query = select(Incident).where(Incident.organization_id == tenant)
    if workflow_id:
        query = query.where(Incident.workflow_id == workflow_id)
    if status:
        query = query.where(Incident.status == status)
    if alerted:
        query = query.where(Incident.last_alert_at.is_not(None))
    if after:
        cursor = await _get(session, tenant, after)
        query = query.where(
            tuple_(Incident.last_seen_at, Incident.id)
            < tuple_(cursor.last_seen_at, cursor.id)
        )
    query = query.order_by(Incident.last_seen_at.desc(), Incident.id.desc()).limit(
        limit
    )
    return [Summary.model_validate(row) for row in await session.scalars(query)]


@router.get("/incidents/{incident_id}")
async def detail(
    incident_id: UUID,
    tenant: Read,
    session: Session,
    limit: Limit = 50,
    before: Annotated[int | None, Query(ge=1, le=2147483647)] = None,
) -> Detail:
    row = await _get(session, tenant, incident_id)
    query = (
        select(Occurrence, Alert)
        .outerjoin(Alert)
        .where(
            Occurrence.organization_id == tenant,
            Occurrence.incident_id == incident_id,
            Occurrence.number <= row.occurrence_count,
        )
        .order_by(Occurrence.number.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(Occurrence.number < before)
    items: list[Evidence] = []
    for link, alert in await session.execute(query):
        item = Evidence.model_validate(link)
        if alert:
            item.alert = service.Policy.model_validate(alert)
        items.append(item)
    return Detail(
        **Summary.model_validate(row).model_dump(),
        occurrences=items,
        next_before=items[-1].number if items and items[-1].number > 1 else None,
    )


@router.post("/incidents/{incident_id}/{action}")
async def transition(
    incident_id: UUID,
    action: Literal["acknowledge", "resolve"],
    body: Action,
    tenant: Manage,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> Summary:
    row = await _get(session, tenant, incident_id, lock=True)
    if (
        row.revision != body.expected_revision
        or row.status == "resolved"
        or (action == "acknowledge" and row.status != "open")
    ):
        raise HTTPException(409, "Refresh the incident before acting")
    row.status = "resolved" if action == "resolve" else "acknowledged"
    row.revision += 1
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            entity_type="incident",
            entity_id=row.id,
            action=f"incident.{row.status}",
            changed_fields=["status"],
            correlation_id=request.state.correlation_id,
        )
    )
    await session.commit()
    return Summary.model_validate(row)
