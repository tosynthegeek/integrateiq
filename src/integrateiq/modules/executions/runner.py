"""Run one pinned workflow step per dispatch."""

import asyncio
from dataclasses import replace
from hashlib import sha256
from typing import Any

import structlog
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import http, rest
from integrateiq.core.config import Settings
from integrateiq.infrastructure.payloads import read_input
from integrateiq.modules.connections.service import (
    MissingConnection,
    enabled_http_revision,
)
from integrateiq.modules.executions import orders, progress, service
from integrateiq.modules.executions.models import StepExecution, TriggerEvent
from integrateiq.modules.executions.progress import StepResult
from integrateiq.modules.executions.service import Claim, Outcome, Result
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.triggers.inputs import decode
from integrateiq.modules.workflows.models import WorkflowVersion
from integrateiq.modules.workflows.payment import (
    PaymentMismatch,
    prepare_payment,
    verify_payment,
)
from integrateiq.modules.workflows.schemas import (
    Definition,
    PaymentOutput,
    SoapOperation,
)

log = structlog.get_logger()


async def _event(receipt: TriggerEvent, settings: Settings) -> dict[str, Any]:
    data = receipt.input_bytes
    if data is None:
        if receipt.object_id is None:
            raise ValueError("Missing input")
        data = await asyncio.to_thread(
            read_input,
            settings.local_storage_path,
            receipt.organization_id,
            receipt.object_id,
            receipt.input_size,
            receipt.input_hash,
        )
    elif len(data) != receipt.input_size or sha256(data).digest() != receipt.input_hash:
        raise ValueError("Corrupt input")
    return decode(data)


async def execute(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, claim: Claim
) -> Result:
    msg = claim.message
    tenant = msg.organization_id
    async with sessions() as session:
        version = await session.get(
            WorkflowVersion, (tenant, claim.workflow_id, claim.workflow_version)
        )
        receipt = await session.get(TriggerEvent, (tenant, claim.trigger_event_id))
        if version is None or receipt is None:
            return Result(Outcome.FAILED, error_code="missing_snapshot")
        done = (
            await session.scalars(
                select(StepExecution)
                .where(
                    StepExecution.organization_id == tenant,
                    StepExecution.execution_id == msg.execution_id,
                    StepExecution.status.in_(("succeeded", "skipped")),
                )
                .order_by(StepExecution.position)
            )
        ).all()

    try:
        definition = Definition.model_validate(version.definition)
        event = await _event(receipt, settings)
    except OSError, ValueError, RecursionError:
        return Result(Outcome.FAILED, error_code="invalid_snapshot")
    if [row.step_id for row in done] != [s.id for s in definition.steps[: len(done)]]:
        return Result(Outcome.FAILED, error_code="invalid_checkpoint")
    if len(done) == len(definition.steps):
        return Result(Outcome.SUCCEEDED)

    outputs = {row.step_id: row.output for row in done if row.output is not None}
    step = definition.steps[len(done)]
    evidence = StepResult(step.id, len(done) + 1)
    success = (
        Outcome.SUCCEEDED
        if evidence.position == len(definition.steps)
        else Outcome.CONTINUE
    )
    if isinstance(step.operation, SoapOperation):
        return await orders.execute(
            sessions, settings, claim, step, evidence, success, event, outputs
        )
    if claim.verification_key:
        return Result(Outcome.UNKNOWN, error_code="verification_unavailable")
    try:
        payment = prepare_payment(step, event, outputs)
    except MappingError as error:
        return Result(Outcome.FAILED, error_code=error.code, step=evidence)
    if payment is None:
        return Result(success, step=replace(evidence, skipped=True))

    try:
        async with sessions.begin() as session:
            config = await enabled_http_revision(
                session,
                tenant,
                step.connection_id,
                step.connection_revision,
                settings,
                "rest",
            )
            run, now = await service.owned(session, claim)
            intent = await progress.begin(
                session, run, evidence, now, definition.retry_policy.max_attempts
            )
    except MissingConnection, http.TargetDenied, ValidationError:
        return Result(
            Outcome.FAILED, error_code="connection_unavailable", step=evidence
        )
    if intent is None:
        return Result(Outcome.FAILED, error_code="retries_exhausted", step=evidence)

    number, trace_id = intent
    evidence = replace(evidence, number=number)
    log.info(
        "payment.request",
        execution_id=str(msg.execution_id),
        step_id=step.id,
        attempt=number,
        trace_id=trace_id.hex,
        correlation_id=str(receipt.correlation_id),
    )
    try:
        async with asyncio.timeout((claim.deadline - now).total_seconds()):
            response = await rest.get_payment(
                config, tenant, settings, payment.payment_id, trace_id
            )
    except http.TargetDenied:
        return Result(Outcome.FAILED, error_code="target_denied", step=evidence)
    except TimeoutError:
        return Result(Outcome.FAILED, error_code="deadline_exceeded", step=evidence)
    evidence = replace(evidence, http_status=response.status)
    if response.error:
        outcome = Outcome.RETRY_SAFE if response.transient else Outcome.FAILED
        return Result(outcome, response.retry_after, response.error, evidence)
    try:
        verified = PaymentOutput.model_validate(decode(response.body))
        output = verify_payment(step, event, outputs, verified)
    except MappingError as error:
        code = error.field if isinstance(error, PaymentMismatch) else error.code
        return Result(Outcome.FAILED, error_code=code, step=evidence)
    except ValueError, RecursionError:
        return Result(Outcome.FAILED, error_code="invalid_response", step=evidence)
    return Result(success, step=replace(evidence, output=output))
