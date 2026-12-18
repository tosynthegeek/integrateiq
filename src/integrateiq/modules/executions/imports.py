"""Execute customer writes, reporting lookups and one page per import."""

import asyncio
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import (
    batch,
    customers,
    http,
    imports,
    postgres,
    report_source,
    sftp,
    sqlserver,
)
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.modules.connections.service import (
    ConnectionConfig,
    MissingConnection,
    enabled_revision,
    validate_revisions,
)
from integrateiq.modules.executions import checkpoints, progress, service, writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.progress import StepResult
from integrateiq.modules.executions.service import Claim, Outcome, Result
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.imports import prepare_input, verify_report
from integrateiq.modules.workflows.schemas import (
    BatchImport,
    ReportLookup,
    WorkflowStep,
)


def proof(customer: batch.Customer) -> writes.Receipt:
    return writes.Receipt(customer.key, customer.canonical(), customer.key)


@dataclass
class Destination:
    client: customers.Customers
    row: batch.Customer
    http_status = None

    async def send(
        self, intent: Intent, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        try:
            return proof(await self.client.put(self.row, operation_key, trace_id))
        except customers.Refused, TargetDenied:
            raise writes.Rejected from None
        except ValueError, RecursionError:
            return None

    async def lookup(
        self, business_key: str, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        try:
            return proof(await self.client.lookup(self.row, trace_id))
        except customers.Refused, TargetDenied, ValueError, RecursionError:
            return None


async def _transfer(
    source: ConnectionConfig,
    target: ConnectionConfig,
    tenant: UUID,
    settings: Settings,
    partition: batch.Partition,
    window: batch.Window,
    trace: UUID,
) -> batch.Page:
    if isinstance(source, postgres.PostgresConfig):
        assert isinstance(target, sqlserver.SqlServerConfig)
        page = await report_source.page(
            postgres.Accounting(source, tenant, settings), partition, window
        )
        records = []
        for row in page.rows:
            if row.value is not None:
                assert isinstance(row.value, batch.Customer)
                records.append(row.value)
        await sqlserver.Reporting(target, tenant, settings).apply(records)
        return page

    assert isinstance(target, postgres.PostgresConfig)
    if isinstance(source, sftp.SftpConfig):
        page = await sftp.Logistics(source, tenant, settings).page(partition, window)
    else:
        assert isinstance(source, http.HttpConfig)
        page = await customers.Customers(source, tenant, settings).page(
            partition, window, trace
        )
    await imports.apply(postgres.Accounting(target, tenant, settings), page)
    return page


async def execute(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    claim: Claim,
    step: WorkflowStep,
    evidence: StepResult,
    success: Outcome,
    event: dict[str, Any],
    outputs: dict[str, dict[str, Any]],
) -> Result:
    tenant = claim.message.organization_id
    try:
        mapped = prepare_input(step, event, outputs)
        if mapped is None:
            return Result(success, step=replace(evidence, skipped=True))
        if isinstance(mapped, batch.Customer):
            customer = mapped

            async def bind(session: AsyncSession) -> tuple[Intent, writes.Destination]:
                config = await enabled_revision(session, tenant, step.pin, settings)
                assert isinstance(config, http.HttpConfig)
                intent = Intent(
                    customers.DESTINATION,
                    customers.PUT,
                    customer.key,
                    customer.canonical(),
                )
                return intent, Destination(
                    customers.Customers(config, tenant, settings), customer
                )

            return await writes.execute(
                sessions, claim, evidence, bind, final=success == Outcome.SUCCEEDED
            )

        if claim.verification_key:
            return Result(Outcome.UNKNOWN, error_code="verification_unavailable")
        op = step.operation
        assert isinstance(op, (BatchImport, ReportLookup))
        async with sessions.begin() as session:
            configs = await validate_revisions(
                session, tenant, step.pins, settings, lock=True
            )
            target = configs[step.connection_id, step.connection_revision]
            run, now = await service.owned(session, claim)
            policy = await service.retry_policy(session, run)
            attempt = await progress.begin(
                session,
                run,
                evidence,
                now,
                policy.max_attempts,
                kind="batch" if isinstance(op, BatchImport) else "read",
            )
            if attempt is None:
                return Result(
                    Outcome.FAILED, error_code="retries_exhausted", step=evidence
                )
            cursor = (
                await checkpoints.load(
                    session,
                    tenant,
                    claim.workflow_id,
                    step.id,
                    op.type,
                    mapped.partition,
                )
                if isinstance(op, BatchImport)
                else None
            )
        number, trace = attempt
        evidence = replace(evidence, number=number)
        async with asyncio.timeout((claim.deadline - now).total_seconds()):
            if isinstance(op, ReportLookup):
                assert isinstance(target, sqlserver.SqlServerConfig)
                assert isinstance(mapped, batch.CustomerKey)
                saved = await sqlserver.Reporting(target, tenant, settings).lookup(
                    mapped
                )
                if saved is None:
                    return Result(
                        Outcome.FAILED, error_code="report_not_found", step=evidence
                    )
                output = verify_report(step, event, outputs, mapped, saved)
                return Result(success, step=replace(evidence, output=output))
            assert cursor is not None
            window = cursor.window(op.page_size, op.overlap_seconds)
            source = configs[op.source_id, op.source_revision]
            page = await _transfer(
                source, target, tenant, settings, mapped, window, trace
            )
        return Result(success, step=evidence, advance=checkpoints.Advance(cursor, page))
    except MappingError as error:
        return Result(Outcome.FAILED, error_code=error.code, step=evidence)
    except MissingConnection, TargetDenied, sftp.AccessDenied:
        return Result(
            Outcome.FAILED, error_code="connection_unavailable", step=evidence
        )
    except postgres.Refused, sqlserver.Refused:
        return Result(Outcome.FAILED, error_code="import_rejected", step=evidence)
    except customers.Refused, ValueError, RecursionError:
        return Result(Outcome.FAILED, error_code="invalid_import_page", step=evidence)
    except OSError:
        # The SQL merge is repeatable even if the commit reply was lost.
        return Result(
            Outcome.RETRY_SAFE, error_code="import_unavailable", step=evidence
        )
