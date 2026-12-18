"""Tenant audit metadata only. Never return request bodies or changed values."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, tuple_

from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.auth import Session, tenant_access
from integrateiq.modules.identity.permissions import Permission

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])
Admin = Annotated[UUID, Depends(tenant_access(Permission.MANAGE_ORGANIZATION))]


class Entry(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    actor_id: UUID
    created_at: datetime
    action: str
    entity_type: str
    entity_id: UUID
    changed_fields: list[str]
    correlation_id: UUID


@router.get("")
async def history(
    tenant: Admin,
    session: Session,
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[Entry]:
    query = select(AuditEvent).filter_by(organization_id=tenant)
    if after:
        cursor = await session.scalar(query.filter_by(id=after))
        if not cursor:
            raise HTTPException(404, "Unknown audit event")
        query = query.where(
            tuple_(AuditEvent.created_at, AuditEvent.id)
            < tuple_(cursor.created_at, cursor.id)
        )
    rows = await session.scalars(
        query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit)
    )
    return [Entry.model_validate(row) for row in rows]
