from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from integrateiq.connectors import http, postgres, sftp, sqlserver
from integrateiq.modules.connections import service
from integrateiq.modules.connections.service import ConnectionInfo, Patch
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission

router = APIRouter(prefix="/api/v1/connections", tags=["connections"])


Tenant = Annotated[UUID, Depends(tenant_access(Permission.MANAGE_CONNECTIONS))]
WriteTenant = Annotated[
    UUID, Depends(tenant_access(Permission.MANAGE_CONNECTIONS, write=True))
]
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
    config: service.ConnectionConfig,
    tenant: WriteTenant,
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
    except http.TargetDenied:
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
    tenant: WriteTenant,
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
    except ValueError, http.TargetDenied:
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
) -> http.ProbeResult:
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
        config = service.parse_config(version.config)
        # Release the database connection before DNS or external I/O.
        await session.commit()
        if isinstance(config, sqlserver.SqlServerConfig):
            return await sqlserver.Reporting(
                config, tenant, request.app.state.settings
            ).health_check()
        if isinstance(config, sftp.SftpConfig):
            return await sftp.Logistics(
                config, tenant, request.app.state.settings
            ).health_check()
        if isinstance(config, postgres.PostgresConfig):
            return await postgres.Accounting(
                config, tenant, request.app.state.settings
            ).health_check()
        return await http.health_check(config, tenant, request.app.state.settings)
    except service.MissingConnection:
        raise HTTPException(404, "Connection not found") from None
    except http.TargetDenied:
        raise HTTPException(422, "Endpoint or credential not approved") from None
    finally:
        active.remove(key)
