"""Keep membership history for audit and serialize changes per organization."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity import service
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.models import Membership, Organization, User
from integrateiq.modules.identity.permissions import Permission

router = APIRouter(prefix="/api/v1/members", tags=["members"])
Admin = Annotated[UUID, Depends(tenant_access(Permission.MANAGE_MEMBERS))]
type Role = Literal["admin", "operator", "viewer"]


class Member(BaseModel):
    user_id: UUID
    display_name: str
    role: str
    active: bool
    revision: int


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=0, le=2147483647)
    role: Role | None


def view(row: Membership, name: str) -> Member:
    return Member(
        user_id=row.user_id,
        display_name=name,
        role=row.role,
        active=row.active,
        revision=row.revision,
    )


@router.get("")
async def members(
    tenant: Admin,
    session: Session,
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[Member]:
    query = (
        select(Membership, User.display_name)
        .join(User)
        .where(Membership.organization_id == tenant)
        .order_by(Membership.user_id)
        .limit(limit)
    )
    if after:
        query = query.where(Membership.user_id > after)
    return [view(row, name) for row, name in await session.execute(query)]


@router.put("/{user_id}")
async def change(
    user_id: UUID,
    body: Change,
    tenant: Admin,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> Member:
    # Acquire the organization first so two admins editing each other cannot
    # both revoke the last admin. Recheck rights after waiting for this lock.
    await session.get(Organization, tenant, with_for_update=True)
    try:
        await service.require_organization_permission(
            session, user.id, tenant, Permission.MANAGE_MEMBERS, lock="share"
        )
    except service.OrganizationUnavailable, service.PermissionDenied:
        raise HTTPException(403, "Membership access changed") from None
    row = await session.get(Membership, (tenant, user_id), with_for_update=True)
    if (row.revision if row else 0) != body.expected_revision:
        raise HTTPException(409, "Refresh the member list before editing")
    subject = await session.get(User, user_id)
    if not subject or (row is None and body.role is None):
        raise HTTPException(404, "Member unavailable")
    if not row:
        row = Membership(
            organization_id=tenant,
            user_id=user_id,
            role=body.role,
            active=True,
            revision=1,
        )
        session.add(row)
        action = "added"
    else:
        if (row.role if row.active else None) == body.role:
            return view(row, subject.display_name)
        if (
            row.active
            and row.role == "admin"
            and not await session.scalar(
                select(Membership.user_id)
                .where(
                    Membership.organization_id == tenant,
                    Membership.active,
                    Membership.role == "admin",
                    Membership.user_id != user_id,
                )
                .limit(1)
            )
        ):
            raise HTTPException(409, "The organization needs an active admin")
        action = (
            "revoked" if not body.role else ("changed" if row.active else "restored")
        )
        row.active = body.role is not None
        row.role = body.role or row.role
        row.revision += 1
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            action=f"membership.{action}",
            entity_type="membership",
            entity_id=user_id,
            changed_fields=["role", "active", "revision"],
            correlation_id=request.state.correlation_id,
        )
    )
    await session.commit()
    return view(row, subject.display_name)
