"""Run a pinned accounting lookup or a recoverable ledger write."""

import asyncio
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import postgres as pg
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.modules.connections.service import MissingConnection, enabled_revision
from integrateiq.modules.executions import progress, service, writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.progress import StepResult
from integrateiq.modules.executions.service import Claim, Outcome, Result
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.accounting import prepare_ledger, verify_ledger
from integrateiq.modules.workflows.schemas import WorkflowStep


def _proof(record: pg.Record) -> writes.Receipt:
    return writes.Receipt(record.order_id, record.canonical(), str(record.reference))


@dataclass
class Destination:
    client: pg.Accounting
    entry: pg.Entry
    http_status = None

    async def send(
        self, intent: Intent, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt:
        try:
            return _proof(await self.client.upsert(self.entry, operation_key))
        except pg.NotConnected:
            raise writes.NotSent from None
        except pg.Refused, TargetDenied:
            raise writes.Rejected from None

    async def lookup(
        self, business_key: str, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        try:
            record = await self.client.lookup(pg.LedgerKey(order_id=business_key))
        except pg.Refused, TargetDenied:
            return None
        return _proof(record) if record else None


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

    async def connect(session: AsyncSession) -> pg.Accounting:
        config = await enabled_revision(session, tenant, step.pin, settings)
        assert isinstance(config, pg.PostgresConfig)
        return pg.Accounting(config, tenant, settings)

    try:
        mapped = prepare_ledger(step, event, outputs)
        if mapped is None:
            return Result(success, step=replace(evidence, skipped=True))
        if isinstance(mapped, pg.Entry):
            entry = mapped

            async def bind(session: AsyncSession) -> tuple[Intent, writes.Destination]:
                client = await connect(session)
                intent = Intent(
                    pg.DESTINATION, pg.UPSERT, entry.order_id, entry.canonical()
                )
                return intent, Destination(client, entry)

            return await writes.execute(
                sessions, claim, evidence, bind, final=success == Outcome.SUCCEEDED
            )

        if claim.verification_key:
            return Result(Outcome.UNKNOWN, error_code="verification_unavailable")
        async with sessions.begin() as session:
            client = await connect(session)
            run, now = await service.owned(session, claim)
            policy = await service.retry_policy(session, run)
            attempt = await progress.begin(
                session, run, evidence, now, policy.max_attempts
            )
        if attempt is None:
            return Result(Outcome.FAILED, error_code="retries_exhausted", step=evidence)
        evidence = replace(evidence, number=attempt[0])
        async with asyncio.timeout((claim.deadline - now).total_seconds()):
            record = await client.lookup(mapped)
        if record is None:
            return Result(
                Outcome.FAILED, error_code="ledger_entry_not_found", step=evidence
            )
        output = verify_ledger(step, event, outputs, record)
        return Result(success, step=replace(evidence, output=output))
    except MappingError as error:
        return Result(Outcome.FAILED, error_code=error.code, step=evidence)
    except MissingConnection, TargetDenied, ValidationError:
        return Result(
            Outcome.FAILED, error_code="connection_unavailable", step=evidence
        )
    except pg.Refused:
        return Result(Outcome.FAILED, error_code="invalid_ledger_entry", step=evidence)
    except OSError:
        return Result(
            Outcome.RETRY_SAFE, error_code="ledger_unreachable", step=evidence
        )
