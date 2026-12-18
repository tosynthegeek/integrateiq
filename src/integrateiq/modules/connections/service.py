from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.connectors import http, postgres, sftp, sqlserver
from integrateiq.connectors.http import HttpConfig
from integrateiq.connectors.postgres import PostgresConfig
from integrateiq.core.config import Settings
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.connections.models import Connection, ConnectionVersion

type ConnectionConfig = (
    HttpConfig | PostgresConfig | sftp.SftpConfig | sqlserver.SqlServerConfig
)
parse_config = TypeAdapter(ConnectionConfig).validate_python


def validate_target(config: ConnectionConfig, tenant: UUID, settings: Settings) -> None:
    if isinstance(config, sftp.SftpConfig):
        sftp.validate_target(config, tenant, settings)
    elif isinstance(config, PostgresConfig):
        postgres.validate_target(config, tenant, settings)
    elif isinstance(config, sqlserver.SqlServerConfig):
        sqlserver.validate_target(config, tenant, settings)
    else:
        http.validate_target(config, tenant, settings)


class Details(BaseModel):
    id: UUID
    revision: int
    enabled: bool


class HttpInfo(HttpConfig, Details):
    pass


class PostgresInfo(PostgresConfig, Details):
    pass


class SftpInfo(sftp.SftpConfig, Details):
    pass


class SqlServerInfo(sqlserver.SqlServerConfig, Details):
    pass


type ConnectionInfo = HttpInfo | PostgresInfo | SftpInfo | SqlServerInfo
parse_info = TypeAdapter(ConnectionInfo).validate_python


class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, strict=True)
    enabled: StrictBool | None = None
    name: str | None = None
    base_url: str | None = None
    auth_type: Literal["none", "bearer", "api_key"] | None = None
    secret_ref: str | None = None
    timeout_seconds: int | None = Field(default=None, strict=True)


class MissingConnection(Exception):
    pass


class StaleRevision(Exception):
    pass


async def load(
    session: AsyncSession,
    organization_id: UUID,
    connection_id: UUID,
    revision: int | None = None,
    *,
    for_update: bool = False,
) -> tuple[Connection, ConnectionVersion]:
    connection = await session.get(
        Connection, (organization_id, connection_id), with_for_update=for_update
    )
    if connection is None:
        raise MissingConnection
    version = await session.get(
        ConnectionVersion,
        (organization_id, connection_id, revision or connection.revision),
    )
    if version is None:
        raise MissingConnection
    return connection, version


def describe(connection: Connection, version: ConnectionVersion) -> ConnectionInfo:
    return parse_info(
        {
            **version.config,
            "id": connection.id,
            "revision": version.revision,
            "enabled": connection.enabled,
        }
    )


async def list_connections(
    session: AsyncSession, organization_id: UUID, after: UUID | None, limit: int
) -> list[ConnectionInfo]:
    query = (
        select(Connection, ConnectionVersion)
        .join(ConnectionVersion)
        .where(
            Connection.organization_id == organization_id,
            ConnectionVersion.revision == Connection.revision,
        )
        .order_by(Connection.id)
        .limit(limit)
    )
    if after:
        query = query.where(Connection.id > after)
    return [describe(conn, version) for conn, version in await session.execute(query)]


def record_revision(
    session: AsyncSession,
    connection: Connection,
    config: ConnectionConfig,
    actor_id: UUID,
    correlation_id: UUID,
    changed: list[str],
) -> ConnectionInfo:
    version = ConnectionVersion(
        organization_id=connection.organization_id,
        connection_id=connection.id,
        revision=connection.revision,
        config=config.model_dump(mode="json"),
    )
    session.add(version)
    session.add(
        AuditEvent(
            organization_id=connection.organization_id,
            actor_id=actor_id,
            action="connection.created"
            if connection.revision == 1
            else "connection.revised",
            entity_type="connection",
            entity_id=connection.id,
            changed_fields=sorted(changed),
            correlation_id=correlation_id,
        )
    )
    return describe(connection, version)


async def register(
    session: AsyncSession,
    organization_id: UUID,
    actor_id: UUID,
    correlation_id: UUID,
    config: ConnectionConfig,
    settings: Settings,
) -> ConnectionInfo:
    validate_target(config, organization_id, settings)
    connection = Connection(organization_id=organization_id)
    session.add(connection)
    await session.flush()
    return record_revision(
        session,
        connection,
        config,
        actor_id,
        correlation_id,
        list(config.model_fields_set),
    )


async def revise(
    session: AsyncSession,
    organization_id: UUID,
    actor_id: UUID,
    correlation_id: UUID,
    connection_id: UUID,
    patch: Patch,
    settings: Settings,
) -> ConnectionInfo:
    connection, prior = await load(
        session, organization_id, connection_id, for_update=True
    )
    if patch.expected_revision != connection.revision:
        raise StaleRevision
    changes = patch.model_dump(exclude_unset=True, exclude={"expected_revision"})
    enabled = changes.pop("enabled", connection.enabled)
    if enabled is None:
        raise ValueError("Invalid enabled flag")
    config = parse_config({**prior.config, **changes})
    changed = [
        key
        for key, value in config.model_dump().items()
        if prior.config.get(key) != value
    ]
    # Disabling must still work if a credential or target has been revoked.
    if changed or enabled:
        validate_target(config, organization_id, settings)
    if enabled != connection.enabled:
        connection.enabled = enabled
        changed.append("enabled")
    if not changed:
        return describe(connection, prior)
    connection.revision += 1
    return record_revision(
        session, connection, config, actor_id, correlation_id, changed
    )


async def validate_revisions(
    session: AsyncSession,
    organization_id: UUID,
    references: set[tuple[UUID, int, str]],
    settings: Settings,
    *,
    lock: bool,
) -> dict[tuple[UUID, int], ConnectionConfig]:
    """Check all pins in one tenant-scoped query without contacting partners."""
    query = (
        select(ConnectionVersion)
        .join(Connection)
        .where(
            ConnectionVersion.organization_id == organization_id,
            Connection.enabled.is_(True),
            tuple_(ConnectionVersion.connection_id, ConnectionVersion.revision).in_(
                {(cid, revision) for cid, revision, _ in references}
            ),
        )
    )
    if lock:
        query = query.with_for_update(read=True, of=Connection)
    versions = (await session.scalars(query)).all()
    if len(versions) != len(references):
        raise MissingConnection
    configs = {}
    for version in versions:
        target = parse_config(version.config)
        if (version.connection_id, version.revision, target.protocol) not in references:
            raise MissingConnection
        validate_target(target, organization_id, settings)
        configs[version.connection_id, version.revision] = target
    return configs


async def enabled_revision(
    session: AsyncSession,
    organization_id: UUID,
    pin: tuple[UUID, int, str],
    settings: Settings,
) -> ConnectionConfig:
    """Keep the enabled switch locked through the committed attempt intent."""
    configs = await validate_revisions(
        session, organization_id, {pin}, settings, lock=True
    )
    connection_id, revision, _ = pin
    return configs[connection_id, revision]
