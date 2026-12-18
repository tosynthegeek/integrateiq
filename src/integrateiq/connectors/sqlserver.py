"""Local SQL Server reporting. Each bounded ODBC job owns one transaction."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from time import monotonic
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from integrateiq.connectors.base import ProbeResult, TargetDenied
from integrateiq.connectors.batch import Customer, CustomerKey
from integrateiq.core.config import Settings

DESTINATION = uuid5(NAMESPACE_URL, "local:reporting/dbo.customers")
# All local connections point at one server. Bound even abandoned ODBC calls.
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="reporting")
_CONTEXT = """
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    EXEC sys.sp_set_session_context @key=N'organization_id', @value=?;
"""
_LOOKUP = """
    SELECT TOP (1) partition_id, customer_id, updated_at, name
    FROM dbo.customers WHERE organization_id=? AND partition_id=? AND customer_id=?
"""
_PROBE = "SELECT TOP (0) partition_id, customer_id, updated_at, name FROM dbo.customers"
_OBSERVE = """
    DECLARE @org uniqueidentifier=?, @part varchar(64)=?;
    SELECT c.partition_id, c.customer_id, c.updated_at, c.name
    FROM OPENJSON(CAST(? AS nvarchar(max))) WITH (id varchar(64) '$') AS keys_to_check
    CROSS APPLY (
        SELECT TOP (2) partition_id, customer_id, updated_at, name
        FROM dbo.customers
        WHERE organization_id=@org AND partition_id=@part
              AND customer_id=keys_to_check.id COLLATE Latin1_General_100_BIN2
    ) AS c;
"""


@dataclass(frozen=True)
class _Keys:
    partition: str
    ids: list[str]


@dataclass(frozen=True)
class _Repair:
    customer: Customer
    observed_digest: str | None


type _Request = _Repair | CustomerKey | list[Customer] | _Keys | None


# Acquire range locks before inserting missing keys. Verify every result in
# Python before committing, including exact Unicode contents at equal versions.
_APPLY = """
    DECLARE @org uniqueidentifier=?, @part varchar(64)=?;
    DECLARE @changes TABLE (
        id varchar(64) COLLATE Latin1_General_100_BIN2 PRIMARY KEY,
        stamp bigint, name nvarchar(240)
    );
    INSERT @changes
        SELECT customer_id, updated_at, name FROM OPENJSON(CAST(? AS nvarchar(max)))
        WITH (customer_id varchar(64), updated_at bigint, name nvarchar(240));

    INSERT dbo.customers (organization_id, partition_id, customer_id, updated_at, name)
        SELECT @org, @part, c.id, c.stamp, c.name FROM @changes c
        WHERE NOT EXISTS (
            SELECT 1 FROM dbo.customers WITH (UPDLOCK, HOLDLOCK)
            WHERE organization_id=@org AND partition_id=@part AND customer_id=c.id
        );
    UPDATE t SET updated_at=c.stamp, name=c.name
        FROM dbo.customers t JOIN @changes c ON c.id=t.customer_id
        WHERE t.organization_id=@org AND t.partition_id=@part AND c.stamp>t.updated_at;
    SELECT t.partition_id, t.customer_id, t.updated_at, t.name
        FROM dbo.customers t JOIN @changes c ON c.id=t.customer_id
        WHERE t.organization_id=@org AND t.partition_id=@part;
"""


class SqlServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    protocol: Literal["sqlserver"]
    name: str = Field(min_length=1, max_length=120)
    target: Literal["reporting"]
    secret_ref: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
    timeout_seconds: int = Field(default=5, ge=1, le=10, strict=True)


class Refused(Exception):
    """Invalid schema, permissions or conflicting report contents."""


def validate_target(
    config: SqlServerConfig, tenant: UUID, settings: Settings
) -> SecretStr:
    secret = settings.local_sqlserver_credentials.get(tenant, {}).get(config.secret_ref)
    if settings.app_env not in {"development", "test"} or not secret:
        raise TargetDenied
    return secret


def _verify(expected: list[Customer], result: list[Customer]) -> None:
    actual = {r.customer_id: r for r in result}
    if len(result) != len(expected):
        raise Refused
    for row in expected:
        saved = actual.get(row.customer_id)
        if (
            not saved
            or saved.partition != row.partition
            or saved.updated_at < row.updated_at
            or (saved.updated_at == row.updated_at and saved != row)
        ):
            raise Refused


@dataclass(frozen=True)
class Reporting:
    config: SqlServerConfig
    tenant: UUID
    settings: Settings

    async def health_check(self) -> ProbeResult:
        try:
            await self._run(None)
            return ProbeResult(healthy=True, reason="ok")
        except TimeoutError:
            return ProbeResult(healthy=False, reason="timeout")
        except Refused:
            return ProbeResult(healthy=False, reason="upstream_error")
        except OSError:
            return ProbeResult(healthy=False, reason="unreachable")

    async def lookup(self, key: CustomerKey) -> Customer | None:
        result = await self._run(key)
        return result[0] if result else None

    async def observe(self, keys: list[CustomerKey]) -> list[Customer]:
        """Read up to two rows per expected key to detect uniqueness drift."""
        if not keys:
            return []
        ids = [key.customer_id for key in keys]
        if (
            len(ids) > 50
            or len(set(ids)) != len(ids)
            or any(key.partition != keys[0].partition for key in keys)
        ):
            raise Refused
        return await self._run(_Keys(keys[0].partition, ids))

    async def apply(self, rows: list[Customer]) -> None:
        if not rows:
            return
        if (
            len(rows) > 50
            or len({r.partition for r in rows}) != 1
            or len({r.customer_id for r in rows}) != len(rows)
        ):
            raise Refused
        await self._run(rows)

    async def repair(self, customer: Customer, observed_digest: str | None) -> None:
        """Compare under a key-range lock, then verify the single replacement."""
        await self._run(_Repair(customer, observed_digest))

    async def _run(self, request: _Request) -> list[Customer]:
        password = validate_target(self.config, self.tenant, self.settings)
        timeout = self.config.timeout_seconds
        async with asyncio.timeout(timeout):
            return await asyncio.get_running_loop().run_in_executor(
                _POOL, self._transaction, password, request, monotonic() + timeout
            )

    def _transaction(
        self,
        password: SecretStr,
        request: _Request,
        deadline: float,
    ) -> list[Customer]:
        # Keep the optional native library out of unrelated workflows.
        try:
            import pyodbc
        except ImportError:
            raise OSError("ODBC unavailable") from None

        org = str(self.tenant)
        escaped = password.get_secret_value().replace("}", "}}")
        dsn = (
            "Driver={ODBC Driver 18 for SQL Server};Server=tcp:reporting,1433;"
            "Database=reporting;Encrypt=yes;TrustServerCertificate=yes;"
            "LongAsMax=yes;UID=report_writer;PWD={" + escaped + "};"
        )
        timeout = self.config.timeout_seconds
        try:
            with closing(pyodbc.connect(dsn, timeout=timeout, autocommit=False)) as db:
                db.timeout = timeout
                cur = db.cursor()
                cur.execute(_CONTEXT, org)
                if request is None:
                    cur.execute(_PROBE)
                    return []
                if isinstance(request, CustomerKey):
                    cur.execute(_LOOKUP, org, request.partition, request.customer_id)
                elif isinstance(request, _Repair):
                    row = request.customer
                    params = (org, row.partition, row.customer_id)
                    cur.execute(
                        "SELECT updated_at,name FROM dbo.customers "
                        "WITH (UPDLOCK,HOLDLOCK) "
                        "WHERE organization_id=? AND partition_id=? AND customer_id=?",
                        *params,
                    )
                    records = cur.fetchmany(2)
                    if len(records) > 1:
                        raise Refused
                    if records:
                        stamp, name = records[0]
                        current = row.model_copy(
                            update={"name": name, "updated_at": stamp}
                        )
                        if current == row:
                            return [row]
                        if (
                            stamp > row.updated_at
                            or current.digest != request.observed_digest
                        ):
                            raise Refused
                        cur.execute(
                            "UPDATE dbo.customers SET updated_at=?,name=? "
                            "WHERE organization_id=? AND partition_id=? "
                            "AND customer_id=?",
                            row.updated_at,
                            row.name,
                            *params,
                        )
                    elif request.observed_digest is None:
                        cur.execute(
                            "INSERT INTO dbo.customers "
                            "(organization_id,partition_id,customer_id,"
                            "updated_at,name) "
                            "VALUES (?,?,?,?,?)",
                            *params,
                            row.updated_at,
                            row.name,
                        )
                    else:
                        raise Refused
                    cur.execute(_LOOKUP, *params)
                elif isinstance(request, _Keys):
                    cur.execute(
                        _OBSERVE, org, request.partition, json.dumps(request.ids)
                    )
                else:
                    payload = json.dumps(
                        [r.model_dump() for r in request], ensure_ascii=False
                    )
                    cur.execute(_APPLY, org, request[0].partition, payload)
                # ODBC can return intermediate row counts before the read-back.
                while cur.description is None:
                    if not cur.nextset():
                        raise Refused
                result = [
                    Customer(partition=p, customer_id=k, updated_at=t, name=n)
                    for p, k, t, n in cur.fetchall()
                ]
                if isinstance(request, _Repair):
                    if result != [request.customer]:
                        raise Refused
                    request = [request.customer]
                if isinstance(request, list):
                    _verify(request, result)
                    if monotonic() >= deadline:
                        raise TimeoutError
                    db.commit()
                return result
        except pyodbc.Error as error:
            state = str(error.args[0]) if error.args else ""
            if state.startswith(("22", "23", "28", "42")):
                raise Refused from None
            raise OSError("Reporting unavailable") from None
        except ValueError:
            raise Refused from None
