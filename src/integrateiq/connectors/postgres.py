"""Bounded accounting operations on the separately provisioned demo database."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

import asyncpg
from asyncpg.prepared_stmt import PreparedStatement
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from integrateiq.connectors.base import ProbeResult, TargetDenied
from integrateiq.core.config import Settings

UPSERT = "order_ledger.upsert"
# Both loopback and Compose reach the same local accounting system.
DESTINATION = uuid5(NAMESPACE_URL, "local:external-postgres/accounting/order_ledger")

FIND = """
    SELECT order_id, payment_id, amount_minor, currency, erp_reference, reference
    FROM accounting.order_ledger
    WHERE organization_id = $1 AND order_id = $2 LIMIT 1
"""
INSERT = """
    INSERT INTO accounting.order_ledger
        (organization_id, order_id, payment_id, amount_minor,
         currency, erp_reference, operation_key)
    VALUES ($1, $2, $3, $4, $5, $6, $7)
    ON CONFLICT (organization_id, order_id) DO NOTHING
"""


class PostgresConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    protocol: Literal["postgresql"]
    name: str = Field(min_length=1, max_length=120)
    target: Literal["accounting"]
    secret_ref: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
    timeout_seconds: int = Field(default=5, ge=1, le=10, strict=True)


class LedgerKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    order_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class Entry(LedgerKey):
    payment_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    amount_minor: int = Field(ge=0, le=999_999_999_999_999_999)
    currency: Literal["USD"]
    erp_reference: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")

    def canonical(self) -> bytes:
        return self.model_dump_json(exclude={"reference"}).encode()


class Record(Entry):
    reference: UUID = Field(strict=False)


class Refused(Exception):
    """A permanent contract or integrity failure before commit."""


class NotConnected(OSError):
    """No command reached the destination."""


def validate_target(
    config: PostgresConfig, tenant: UUID, settings: Settings
) -> SecretStr:
    password = settings.local_postgres_credentials.get(tenant, {}).get(
        config.secret_ref
    )
    if (
        settings.app_env not in {"development", "test"}
        or settings.accounting_host not in {"127.0.0.1", "external-postgres"}
        or not password
    ):
        raise TargetDenied
    return password


@dataclass(frozen=True)
class Accounting:
    config: PostgresConfig
    tenant: UUID
    settings: Settings

    @asynccontextmanager
    async def transaction(self, *, write: bool) -> AsyncIterator[asyncpg.Connection]:
        password = validate_target(self.config, self.tenant, self.settings)
        timeout = self.config.timeout_seconds
        host = self.settings.accounting_host
        conn = None
        committing = False
        try:
            async with asyncio.timeout(timeout):
                conn = await asyncpg.connect(
                    host=host,
                    port=55433 if host == "127.0.0.1" else 5432,
                    user="ledger_writer",
                    database="accounting",
                    password=password.get_secret_value(),
                    ssl=False,
                    timeout=timeout,
                    command_timeout=timeout,
                    server_settings={
                        "search_path": "pg_catalog",
                        "statement_timeout": str(timeout * 1000),
                    },
                )
                async with conn.transaction(
                    isolation="read_committed", readonly=not write
                ):
                    await conn.fetchval(
                        "SELECT set_config('integrateiq.tenant', $1, true)",
                        str(self.tenant),
                    )
                    yield conn
                    committing = True
        except (
            asyncpg.IntegrityConstraintViolationError,
            asyncpg.UndefinedColumnError,
            asyncpg.UndefinedTableError,
            asyncpg.InsufficientPrivilegeError,
            asyncpg.DataError,
        ):
            raise Refused from None
        except asyncpg.PostgresError, asyncpg.InterfaceError, OSError:
            if conn is None:
                raise NotConnected from None
            if committing:
                raise OSError("Accounting commit unconfirmed") from None
            raise
        finally:
            if conn is not None:
                conn.terminate()

    @asynccontextmanager
    async def _transaction(
        self, *, write: bool
    ) -> AsyncIterator[tuple[asyncpg.Connection, PreparedStatement]]:
        async with self.transaction(write=write) as conn:
            # Check the projected SQL types even when the table is empty.
            query = await conn.prepare(FIND)
            types = tuple(a.type.name for a in query.get_attributes())
            if types != (
                "varchar",
                "varchar",
                "int8",
                "varchar",
                "varchar",
                "uuid",
            ):
                raise Refused
            yield conn, query

    async def _find(self, query: PreparedStatement, key: LedgerKey) -> Record | None:
        row = await query.fetchrow(self.tenant, key.order_id)
        if row is None:
            return None
        try:
            record = Record.model_validate(dict(row))
        except ValueError:
            raise Refused from None
        if record.order_id != key.order_id:
            raise Refused
        return record

    async def lookup(self, key: LedgerKey) -> Record | None:
        try:
            async with self._transaction(write=False) as (_, query):
                return await self._find(query, key)
        except asyncpg.PostgresError, asyncpg.InterfaceError:
            raise OSError("Accounting lookup failed") from None

    async def upsert(self, entry: Entry, operation_key: UUID) -> Record:
        try:
            async with self._transaction(write=True) as (conn, query):
                await conn.execute(
                    INSERT,
                    self.tenant,
                    entry.order_id,
                    entry.payment_id,
                    entry.amount_minor,
                    entry.currency,
                    entry.erp_reference,
                    operation_key,
                )
                # A second statement sees concurrent inserts under READ COMMITTED.
                record = await self._find(query, entry)
                if record is None or record.canonical() != entry.canonical():
                    raise Refused
                return record
        except asyncpg.PostgresError, asyncpg.InterfaceError:
            raise OSError("Accounting write unavailable") from None

    async def health_check(self) -> ProbeResult:
        try:
            async with self._transaction(write=False) as (conn, _):
                await conn.execute("SELECT 1 FROM accounting.order_ledger LIMIT 0")
        except TimeoutError:
            return ProbeResult(healthy=False, reason="timeout")
        except Refused, OSError, asyncpg.PostgresError, asyncpg.InterfaceError:
            return ProbeResult(healthy=False, reason="unreachable")
        return ProbeResult(healthy=True, reason="ok")
