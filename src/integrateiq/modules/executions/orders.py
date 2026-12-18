"""Bind an approved SOAP destination inside the attempt transaction."""

import asyncio
from dataclasses import dataclass, replace
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import http
from integrateiq.connectors import order_xml as xml
from integrateiq.connectors.soap import NotConnected, Order, Orders
from integrateiq.core.config import Settings
from integrateiq.modules.connections.service import (
    MissingConnection,
    enabled_revision,
)
from integrateiq.modules.executions import progress, service, writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.progress import StepResult
from integrateiq.modules.executions.service import Claim, Outcome, Result
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.orders import prepare_order, verify_lookup
from integrateiq.modules.workflows.schemas import WorkflowStep


def destination_id(config: http.HttpConfig) -> UUID:
    # Aliases and new connection revisions for one service share the ledger.
    origin = config.base_url
    if origin in http.SOAP_SIMULATORS:
        origin = "local:erp-soap"
    return uuid5(NAMESPACE_URL, origin + "/orders")


class ContractMismatch(writes.Rejected):
    code = "soap_contract_mismatch"


@dataclass
class Destination:
    client: Orders
    body: bytes

    @property
    def http_status(self) -> int | None:
        return self.client.status

    async def _call(
        self, action: str, body: bytes, key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        try:
            response = await self.client.call(action, body, trace_id, key)
        except NotConnected:
            raise writes.NotSent from None
        except xml.Fault as fault:
            if action == xml.CREATE and fault.code == "SchemaMismatch":
                raise ContractMismatch from None
            if action == xml.CREATE and fault.code in {"InvalidOrder", "OrderConflict"}:
                raise writes.Rejected from None
            return None
        except ValueError, http.TargetDenied:
            return None
        return writes.Receipt(
            response.PurchaseOrderID, response.content(), response.Reference
        )

    async def send(
        self, intent: Intent, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        return await self._call(xml.CREATE, self.body, operation_key, trace_id)

    async def lookup(
        self, business_key: str, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        body = xml.request(xml.LOOKUP, {"PurchaseOrderID": business_key})
        return await self._call(xml.LOOKUP, body, operation_key, trace_id)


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
        prepared = prepare_order(step, event, outputs)
        if prepared is None:
            return Result(success, step=replace(evidence, skipped=True))
        model, body = prepared

        async def connect(session: AsyncSession) -> Orders:
            config = await enabled_revision(session, tenant, step.pin, settings)
            assert isinstance(config, http.HttpConfig)
            return Orders(config, tenant, settings)

        if isinstance(model, Order):
            order = model

            async def bind(session: AsyncSession) -> tuple[Intent, writes.Destination]:
                client = await connect(session)
                destination = Destination(client, body)
                intent = Intent(
                    destination_id(client.config),
                    xml.CREATE,
                    order.PurchaseOrderID,
                    order.canonical(),
                )
                return intent, destination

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
        number, trace = attempt
        evidence = replace(evidence, number=number)
        try:
            async with asyncio.timeout((claim.deadline - now).total_seconds()):
                receipt = await client.call(xml.LOOKUP, body, trace)
            output = verify_lookup(step, event, outputs, receipt)
        except xml.Fault as fault:
            code = "order_not_found" if fault.code == "OrderNotFound" else "soap_fault"
        except OSError:
            return Result(
                Outcome.RETRY_SAFE,
                error_code="soap_unreachable",
                step=replace(evidence, http_status=client.status),
            )
        except MappingError as error:
            code = error.code
        except ValueError, http.TargetDenied:
            code = "invalid_soap_response"
        else:
            return Result(
                success,
                step=replace(evidence, output=output, http_status=client.status),
            )
        return Result(
            Outcome.FAILED,
            error_code=code,
            step=replace(evidence, http_status=client.status),
        )
    except MappingError as error:
        return Result(Outcome.FAILED, error_code=error.code, step=evidence)
    except MissingConnection, http.TargetDenied, ValidationError:
        return Result(
            Outcome.FAILED, error_code="connection_unavailable", step=evidence
        )
