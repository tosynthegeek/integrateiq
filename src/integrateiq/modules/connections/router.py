from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from integrateiq.connectors import rest
from integrateiq.modules.connections import service
from integrateiq.modules.connections.service import ConnectionInfo, Patch
from integrateiq.modules.identity.auth import CurrentUser, Session
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.identity.service import (
    OrganizationUnavailable,
    PermissionDenied,
    require_organization_permission,
)

router = APIRouter(prefix="/api/v1/connections", tags=["connections"])


async def manager(
    request: Request,
    user: CurrentUser,
    session: Session,
    x_organization_id: Annotated[UUID, Header()],
) -> UUID:
    try:
        await require_organization_permission(
            session,
            user.id,
            x_organization_id,
            Permission.MANAGE_CONNECTIONS,
            for_update=request.method in {"POST", "PATCH"},
        )
    except OrganizationUnavailable:
        raise HTTPException(404, "Organization not found") from None
    except PermissionDenied:
        raise HTTPException(403, "Permission denied") from None
    return x_organization_id


Tenant = Annotated[UUID, Depends(manager)]
Revision = Annotated[int | None, Query(ge=1, le=2147483647)]


@router.get("")
async def connections(
    tenant: Tenant,
    session: Session,
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ConnectionInfo]:
    return await service.list_connections(session, tenant, after, limit)


@router.post("", status_code=201)
async def create_connection(
    config: rest.RestConfig,
    tenant: Tenant,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> ConnectionInfo:
    try:
        result = await service.register(
            session,
            tenant,
            user.id,
            request.state.correlation_id,
            config,
            request.app.state.settings,
        )
    except rest.TargetDenied:
        raise HTTPException(422, "Endpoint or credential not approved") from None
    await session.commit()
    return result


@router.get("/{connection_id}")
async def get_connection(
    connection_id: UUID,
    tenant: Tenant,
    session: Session,
    revision: Revision = None,
) -> ConnectionInfo:
    try:
        return service.describe(
            *await service.load(session, tenant, connection_id, revision)
        )
    except service.MissingConnection:
        raise HTTPException(404, "Connection not found") from None


@router.patch("/{connection_id}")
async def update_connection(
    connection_id: UUID,
    patch: Patch,
    tenant: Tenant,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> ConnectionInfo:
    try:
        result = await service.revise(
            session,
            tenant,
            user.id,
            request.state.correlation_id,
            connection_id,
            patch,
            request.app.state.settings,
        )
    except service.MissingConnection:
        raise HTTPException(404, "Connection not found") from None
    except service.StaleRevision:
        raise HTTPException(409, "Connection revision changed") from None
    except ValueError, rest.TargetDenied:
        raise HTTPException(422, "Invalid or unapproved configuration") from None
    await session.commit()
    return result


@router.post("/{connection_id}/test")
async def test_connection(
    connection_id: UUID,
    tenant: Tenant,
    session: Session,
    request: Request,
    revision: Revision = None,
) -> rest.ProbeResult:
    active: set[tuple[UUID, UUID]] = request.app.state.active_probes
    key = tenant, connection_id
    if key in active:
        raise HTTPException(409, "Connection check already running")
    active.add(key)
    try:
        connection, version = await service.load(
            session, tenant, connection_id, revision
        )
        if not connection.enabled:
            raise HTTPException(409, "Connection disabled")
        config = rest.RestConfig.model_validate(version.config)
        # Release the database connection before DNS or external I/O.
        await session.commit()
        return await rest.health_check(config, tenant, request.app.state.settings)
    except service.MissingConnection:
        raise HTTPException(404, "Connection not found") from None
    except rest.TargetDenied:
        raise HTTPException(422, "Endpoint or credential not approved") from None
    finally:
        active.remove(key)
