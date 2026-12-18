"""Run pinned shipment reads and recoverable CSV uploads."""

import asyncio
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import sftp, shipments
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.modules.connections.service import MissingConnection, enabled_revision
from integrateiq.modules.executions import progress, service, writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.progress import StepResult
from integrateiq.modules.executions.service import Claim, Outcome, Result
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.schemas import WorkflowStep
from integrateiq.modules.workflows.shipping import prepare_shipment, verify_shipment


def _proof(record: shipments.Shipment) -> writes.Receipt:
    return writes.Receipt(record.order_id, record.encode(), record.digest)


@dataclass
class Destination:
    client: sftp.Logistics
    entry: shipments.Shipment
    http_status = None

    async def send(
        self, intent: Intent, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt:
        try:
            return _proof(await self.client.upload(self.entry))
        except sftp.NotPublished:
            raise writes.NotSent from None
        except sftp.AccessDenied:
            raise writes.AccessDenied from None
        except sftp.Conflict, shipments.InvalidShipment, TargetDenied:
            raise writes.Rejected from None

    async def lookup(
        self, business_key: str, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        try:
            record = await self.client.download(shipments.Key(order_id=business_key))
        except shipments.InvalidShipment, TargetDenied, sftp.AccessDenied:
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

    async def connect(session: AsyncSession) -> sftp.Logistics:
        config = await enabled_revision(session, tenant, step.pin, settings)
        assert isinstance(config, sftp.SftpConfig)
        return sftp.Logistics(config, tenant, settings)

    try:
        mapped = prepare_shipment(step, event, outputs)
        if mapped is None:
            return Result(success, step=replace(evidence, skipped=True))
        if isinstance(mapped, shipments.Shipment):
            entry = mapped

            async def bind(session: AsyncSession) -> tuple[Intent, writes.Destination]:
                client = await connect(session)
                intent = Intent(
                    sftp.DESTINATION, sftp.UPLOAD, entry.order_id, entry.encode()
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
            record = (
                await client.list_files(mapped)
                if isinstance(mapped, shipments.Filter)
                else await client.download(mapped)
            )
        if record is None:
            return Result(
                Outcome.FAILED, error_code="shipment_not_found", step=evidence
            )
        output = verify_shipment(step, event, outputs, mapped, record)
        return Result(success, step=replace(evidence, output=output))
    except MappingError as error:
        return Result(Outcome.FAILED, error_code=error.code, step=evidence)
    except MissingConnection, TargetDenied, ValidationError, sftp.AccessDenied:
        return Result(
            Outcome.FAILED, error_code="connection_unavailable", step=evidence
        )
    except shipments.InvalidShipment:
        return Result(Outcome.FAILED, error_code="invalid_shipment", step=evidence)
    except OSError:
        return Result(Outcome.RETRY_SAFE, error_code="sftp_unreachable", step=evidence)
