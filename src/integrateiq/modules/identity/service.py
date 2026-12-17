from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.models import Membership, Organization
from integrateiq.modules.identity.permissions import Permission, permissions_for


def active_memberships(user_id: UUID) -> Select[Organization, str]:
    return (
        select(Organization, Membership.role)
        .join(Membership)
        .where(Membership.user_id == user_id, Organization.status == "active")
    )


class OrganizationUnavailable(Exception):
    pass


class PermissionDenied(Exception):
    pass


async def require_organization_permission(
    session: AsyncSession,
    actor_id: UUID,
    organization_id: UUID,
    permission: Permission,
    *,
    for_update: bool = False,
) -> Organization:
    query = active_memberships(actor_id).where(Organization.id == organization_id)
    if for_update:
        # Keep role and status stable until the mutation and audit commit.
        query = query.with_for_update()
    result = await session.execute(query)
    row = result.one_or_none()
    if row is None:
        raise OrganizationUnavailable
    organization, role = row
    if permission not in permissions_for(role):
        raise PermissionDenied
    return organization


async def rename_organization(
    session: AsyncSession,
    actor_id: UUID,
    organization_id: UUID,
    name: str,
    correlation_id: UUID,
) -> Organization:
    organization = await require_organization_permission(
        session,
        actor_id,
        organization_id,
        Permission.MANAGE_ORGANIZATION,
        for_update=True,
    )
    if organization.name != name:
        organization.name = name
        session.add(
            AuditEvent(
                organization_id=organization.id,
                actor_id=actor_id,
                action="organization.renamed",
                entity_type="organization",
                entity_id=organization.id,
                changed_fields=["name"],
                correlation_id=correlation_id,
            )
        )
    return organization
