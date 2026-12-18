"""Run a customer version PUT or one bounded, repeatable SQL import."""

import asyncio
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import batch, customers, http, imports, postgres, sftp
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.modules.connections.service import (
    MissingConnection,
    enabled_revision,
    validate_revisions,
)
from integrateiq.modules.executions import checkpoints, progress, service, writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.progress import StepResult
from integrateiq.modules.executions.service import Claim, Outcome, Result
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.imports import prepare_input
from integrateiq.modules.workflows.schemas import BatchImport, WorkflowStep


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
        assert isinstance(op, BatchImport)
        async with sessions.begin() as session:
            configs = await validate_revisions(
                session, tenant, step.pins, settings, lock=True
            )
            source = configs[op.source_id, op.source_revision]
            target = configs[step.connection_id, step.connection_revision]
            assert isinstance(target, postgres.PostgresConfig)
            run, now = await service.owned(session, claim)
            policy = await service.retry_policy(session, run)
            attempt = await progress.begin(
                session, run, evidence, now, policy.max_attempts, kind="batch"
            )
            if attempt is None:
                return Result(
                    Outcome.FAILED, error_code="retries_exhausted", step=evidence
                )
            cursor = await checkpoints.load(
                session, tenant, claim.workflow_id, step.id, op.type, mapped.partition
            )
        number, trace = attempt
        evidence = replace(evidence, number=number)
        window = cursor.window(op.page_size, op.overlap_seconds)
        async with asyncio.timeout((claim.deadline - now).total_seconds()):
            if isinstance(source, sftp.SftpConfig):
                page = await sftp.Logistics(source, tenant, settings).page(
                    mapped, window
                )
            else:
                assert isinstance(source, http.HttpConfig)
                page = await customers.Customers(source, tenant, settings).page(
                    mapped, window, trace
                )
            await imports.apply(postgres.Accounting(target, tenant, settings), page)
        return Result(success, step=evidence, advance=checkpoints.Advance(cursor, page))
    except MappingError as error:
        return Result(Outcome.FAILED, error_code=error.code, step=evidence)
    except MissingConnection, TargetDenied, sftp.AccessDenied:
        return Result(
            Outcome.FAILED, error_code="connection_unavailable", step=evidence
        )
    except postgres.Refused:
        return Result(Outcome.FAILED, error_code="import_rejected", step=evidence)
    except customers.Refused, ValueError, RecursionError:
        return Result(Outcome.FAILED, error_code="invalid_import_page", step=evidence)
    except OSError:
        # The SQL merge is repeatable even if the commit reply was lost.
        return Result(
            Outcome.RETRY_SAFE, error_code="import_unavailable", step=evidence
        )
