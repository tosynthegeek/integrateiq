"""Operator actions on existing runs. All changes share the audit transaction."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.connectors import customers, postgres, sftp, sqlserver
from integrateiq.connectors.http import HttpConfig
from integrateiq.core.config import Settings
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.connections.service import validate_revisions
from integrateiq.modules.executions import orders, service
from integrateiq.modules.executions.models import (
    BusinessEffect,
    Execution,
    StepAttempt,
    StepExecution,
    TriggerEvent,
)
from integrateiq.modules.executions.snapshot import load_event
from integrateiq.modules.mapping.contracts import validate_record
from integrateiq.modules.triggers.scheduling import blocks_recovery
from integrateiq.modules.workflows.models import WorkflowVersion
from integrateiq.modules.workflows.schemas import (
    Definition,
    Webhook,
    WorkflowStep,
)

type Mode = Literal["resume", "replay"]
# A new observation or restored access can change these outcomes on the same pin.
RESUMABLE = {
    "payment_not_paid",
    "connection_unavailable",
    "organization_disabled",
    "order_not_found",
    "ledger_entry_not_found",
    "report_not_found",
    "shipment_not_found",
    "write_access_denied",
    "target_denied",
    "invalid_response",
    "invalid_soap_response",
    "unexpected_http_status",
    "effect_retry_pending",
}


class Conflict(Exception):
    """No work can be dispatched under the requested recovery conditions."""


class Write(BaseModel):
    step_id: str
    action: str
    connection_id: UUID
    connection_revision: int


class Review(BaseModel):
    mode: Mode
    target_version: int
    expected_generation: int
    start_step: str
    writes: list[Write]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    mode: Mode
    target_version: int = Field(strict=True, ge=1, le=2147483647)
    expected_generation: int = Field(strict=True, ge=1, le=2147483647)
    approved_writes: list[str] = Field(max_length=100)
    request_id: UUID | None = None

    @model_validator(mode="after")
    def replay_identity(self) -> Self:
        if (self.mode == "replay") != (self.request_id is not None):
            raise ValueError("Supply a request ID only for a linked replay")
        return self


def audit(
    session: AsyncSession,
    run: Execution,
    user: UUID,
    correlation: UUID,
    action: str,
    fields: list[str],
) -> None:
    session.add(
        AuditEvent(
            organization_id=run.organization_id,
            actor_id=user,
            correlation_id=correlation,
            action=action,
            entity_type="execution",
            entity_id=run.id,
            changed_fields=fields,
        )
    )


async def cancel(
    session: AsyncSession, run: Execution, user: UUID, correlation: UUID
) -> None:
    if run.cancel_requested:
        return
    if run.status not in {"pending", "running", "retry_wait"}:
        raise Conflict
    run.cancel_requested = True
    # A cancelled owner can no longer retry a proven-unsent write. Close
    # only that reservation, never one with an ambiguous or confirmed result.
    await session.execute(
        update(BusinessEffect)
        .where(
            BusinessEffect.organization_id == run.organization_id,
            BusinessEffect.status == "retryable",
            BusinessEffect.operation_key.in_(
                select(StepAttempt.operation_key).where(
                    StepAttempt.organization_id == run.organization_id,
                    StepAttempt.execution_id == run.id,
                    StepAttempt.kind == "write",
                )
            ),
        )
        .values(status="rejected")
    )
    await session.execute(
        update(StepExecution)
        .where(
            StepExecution.organization_id == run.organization_id,
            StepExecution.execution_id == run.id,
            StepExecution.status == "retry_wait",
        )
        .values(status="cancelled")
    )
    if run.status != "running":
        service.cancel_at_boundary(run)
        await service.terminal(session, run, await service.database_time(session))
    audit(
        session,
        run,
        user,
        correlation,
        "execution.cancel_requested",
        ["cancel_requested"],
    )


async def _resume_position(
    session: AsyncSession, run: Execution, definition: Definition
) -> int:
    if (
        run.status != "failed"
        or run.failure_code not in RESUMABLE
        or (run.deadline_at and run.deadline_at <= await service.database_time(session))
    ):
        raise Conflict
    steps = (
        await session.execute(
            select(
                StepExecution.step_id, StepExecution.status, StepExecution.attempt_count
            )
            .where(
                StepExecution.organization_id == run.organization_id,
                StepExecution.execution_id == run.id,
            )
            .order_by(StepExecution.position)
        )
    ).all()
    for index, (step_id, status, attempts) in enumerate(steps):
        if index >= len(definition.steps) or step_id != definition.steps[index].id:
            raise Conflict
        if status in {"skipped", "succeeded"}:
            continue
        if (
            index != len(steps) - 1
            or status not in {"failed", "interrupted", "retry_wait"}
            or attempts >= definition.retry_policy.max_attempts
        ):
            raise Conflict
        return index
    if len(steps) >= len(definition.steps):
        raise Conflict
    return len(steps)


def _writes(steps: list[WorkflowStep]) -> list[Write]:
    return [
        Write(
            step_id=step.id,
            action=action,
            connection_id=step.connection_id,
            connection_revision=step.connection_revision,
        )
        for step in steps
        if (action := step.write_action) is not None
    ]


async def review(
    session: AsyncSession,
    source: Execution,
    settings: Settings,
    mode: Mode,
    target_version: int,
    *,
    lock: bool,
    correction: bool = False,
) -> Review:
    tenant = source.organization_id
    if source.verification_key or source.status not in {
        "succeeded",
        "failed",
        "cancelled",
    }:
        raise Conflict
    if target_version < source.workflow_version or (
        (mode == "resume" or (source.status == "failed" and not correction))
        and target_version != source.workflow_version
    ):
        raise Conflict
    # Serialize decisions across a whole replay family, including sibling requests.
    receipt = await session.get(
        TriggerEvent, (tenant, source.trigger_event_id), with_for_update=lock
    )
    if receipt is None or receipt.kind in ("repair", "gateway"):
        raise Conflict
    if await blocks_recovery(session, source, lock=lock):
        raise Conflict
    family = select(Execution.id).where(
        Execution.organization_id == tenant,
        Execution.trigger_event_id == source.trigger_event_id,
    )
    if await session.scalar(
        select(
            family.where(
                Execution.status.in_(
                    ("pending", "running", "retry_wait", "outcome_unknown")
                )
            ).exists()
        )
    ):
        raise Conflict
    if mode == "resume" and await session.scalar(
        select(family.where(Execution.replay_of == source.id).exists())
    ):
        raise Conflict
    version = await session.get(
        WorkflowVersion, (tenant, source.workflow_id, target_version)
    )
    if version is None:
        raise Conflict
    definition = Definition.model_validate(version.definition)
    trigger = definition.trigger
    if trigger.type != receipt.kind or (
        isinstance(trigger, Webhook) and trigger.event_type != receipt.event_type
    ):
        raise Conflict
    start = (
        await _resume_position(session, source, definition) if mode == "resume" else 0
    )
    steps = definition.steps[start:]
    event = await load_event(receipt, settings)
    for step in steps:
        validate_record(event, step.mapping.source_schema, "source")
    configs = await validate_revisions(
        session,
        tenant,
        {pin for step in steps for pin in step.pins},
        settings,
        lock=lock,
    )
    writes = _writes(steps)
    if mode == "replay":
        # A changed destination could bypass deduplication. Compare like operations.
        rows = await session.execute(
            select(
                BusinessEffect.operation,
                BusinessEffect.destination_id,
                BusinessEffect.status,
            )
            .join(StepAttempt)
            .where(
                BusinessEffect.organization_id == tenant,
                BusinessEffect.status.in_(("confirmed", "retryable")),
                StepAttempt.execution_id.in_(family),
            )
            .distinct()
        )
        confirmed: dict[str, set[UUID]] = {}
        for action, destination, status in rows:
            # A linked replay would strand an unsent write. Only the original
            # execution can claim it, and creating a child prevents resume.
            if status == "retryable":
                raise Conflict
            confirmed.setdefault(action, set()).add(destination)
        for write in writes:
            config = configs[write.connection_id, write.connection_revision]
            if isinstance(config, HttpConfig):
                target = (
                    customers.DESTINATION
                    if config.protocol == "rest"
                    else orders.destination_id(config)
                )
            elif isinstance(config, postgres.PostgresConfig):
                target = postgres.DESTINATION
            elif isinstance(config, sqlserver.SqlServerConfig):
                target = sqlserver.DESTINATION
            else:
                target = sftp.DESTINATION
            if write.action in confirmed and target not in confirmed[write.action]:
                raise Conflict
    return Review(
        mode=mode,
        target_version=target_version,
        expected_generation=source.generation,
        start_step=steps[0].id,
        writes=writes,
    )


async def authorize(
    session: AsyncSession,
    source: Execution,
    settings: Settings,
    command: Command,
    user: UUID,
    correlation: UUID,
) -> Execution:
    if command.expected_generation != source.generation:
        raise Conflict
    if command.request_id:
        prior = await session.scalar(
            select(Execution).where(
                Execution.organization_id == source.organization_id,
                Execution.trigger_event_id == source.trigger_event_id,
                Execution.replay_of == source.id,
                Execution.replay_request_id == command.request_id,
            )
        )
        if prior:
            if prior.workflow_version != command.target_version:
                raise Conflict
            version = await session.get(
                WorkflowVersion,
                (prior.organization_id, prior.workflow_id, prior.workflow_version),
            )
            if version is None:
                raise Conflict
            writes = _writes(Definition.model_validate(version.definition).steps)
            if command.approved_writes != [write.step_id for write in writes]:
                raise Conflict
            return prior
    plan = await review(
        session, source, settings, command.mode, command.target_version, lock=True
    )
    if command.approved_writes != [write.step_id for write in plan.writes]:
        raise Conflict
    if command.mode == "resume":
        run = source
        run.status = "pending"
        run.failure_code = None
        run.finished_at = None
        run.generation += 1
        audit(
            session,
            run,
            user,
            correlation,
            "execution.resumed",
            ["status", "failure_code", "generation"],
        )
    else:
        assert command.request_id is not None
        run = await linked(session, source, command.target_version, command.request_id)
        audit(
            session,
            run,
            user,
            correlation,
            "execution.replayed",
            ["replay_of", "workflow_version"],
        )
    service.dispatch(session, run, await service.database_time(session))
    return run


async def linked(
    session: AsyncSession, source: Execution, target_version: int, request_id: UUID
) -> Execution:
    run = Execution(
        organization_id=source.organization_id,
        workflow_id=source.workflow_id,
        workflow_version=target_version,
        trigger_event_id=source.trigger_event_id,
        replay_of=source.id,
        replay_request_id=request_id,
    )
    session.add(run)
    await session.flush()
    return run
