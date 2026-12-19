"""Reserve a receipt and pin the published version before dispatch or inline work."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.connectors.soap import OrderId
from integrateiq.core.config import Settings
from integrateiq.infrastructure import managed, payloads
from integrateiq.modules.executions.models import Execution, TriggerEvent
from integrateiq.modules.executions.service import dispatch
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.mapping.contracts import MappingError, validate_record
from integrateiq.modules.triggers.inputs import INLINE_LIMIT, encode
from integrateiq.modules.workflows.models import Workflow, WorkflowVersion
from integrateiq.modules.workflows.schemas import (
    Definition,
    GatewayPayment,
    PaymentLookup,
    Webhook,
)


class WorkflowUnavailable(Exception):
    pass


class SubmissionConflict(Exception):
    pass


@dataclass(frozen=True)
class Submission:
    tenant: UUID
    workflow_id: UUID
    key: str
    event: dict[str, Any]
    correlation_id: UUID
    actor_id: UUID | None = None
    endpoint_id: UUID | None = None
    event_type: str | None = None
    expected_version: int | None = None
    scheduled: bool = False
    gateway: bool = False

    @property
    def kind(self) -> str:
        if self.gateway:
            return "gateway"
        if self.scheduled:
            return "schedule"
        return "webhook" if self.endpoint_id else "manual"


async def _original(
    session: AsyncSession, request: Submission, digest: bytes
) -> Execution:
    # Under READ COMMITTED this new statement sees the winning transaction.
    query = (
        select(Execution, TriggerEvent.input_hash, TriggerEvent.event_type)
        .join(TriggerEvent)
        .where(
            Execution.replay_of.is_(None),
            TriggerEvent.organization_id == request.tenant,
            TriggerEvent.kind == request.kind,
            TriggerEvent.trigger_id == (request.endpoint_id or request.workflow_id),
            TriggerEvent.event_key == request.key,
        )
    )
    execution, original_hash, event_type = (await session.execute(query)).one()
    if (
        execution.workflow_id != request.workflow_id
        or event_type != request.event_type
        or original_hash != digest
        or (
            request.gateway
            and request.expected_version is not None
            and execution.workflow_version != request.expected_version
        )
    ):
        raise SubmissionConflict
    return execution


async def accept(
    session: AsyncSession, settings: Settings, request: Submission
) -> Execution:
    tenant = request.tenant
    if request.kind not in ("manual", "gateway"):
        # Manual access already locks the caller's active membership and tenant.
        organization = await session.get(
            Organization, tenant, with_for_update={"read": True}
        )
        if organization is None or organization.status != "active":
            raise WorkflowUnavailable

    version = await session.scalar(
        select(Workflow.published_version)
        .where(Workflow.organization_id == tenant, Workflow.id == request.workflow_id)
        .with_for_update(read=True)
    )
    if version is None:
        raise WorkflowUnavailable
    if not version:
        raise SubmissionConflict

    content = encode(request.event)
    digest = sha256(content).digest()
    object_id = uuid4() if len(content) > INLINE_LIMIT else None
    receipt_id = await session.scalar(
        insert(TriggerEvent)
        .values(
            organization_id=tenant,
            id=uuid4(),
            kind=request.kind,
            trigger_id=request.endpoint_id or request.workflow_id,
            event_key=request.key,
            event_type=request.event_type,
            actor_id=request.actor_id,
            correlation_id=request.correlation_id,
            input_hash=digest,
            input_size=len(content),
            input_bytes=None if object_id else content,
            object_id=object_id,
        )
        .on_conflict_do_nothing(constraint="uq_trigger_receipt")
        .returning(TriggerEvent.id)
    )
    if receipt_id is None:
        return await _original(session, request, digest)

    # Only new receipts need to match today's trigger and input contract.
    if request.expected_version is not None and request.expected_version != version:
        raise SubmissionConflict
    published = await session.get(
        WorkflowVersion, (tenant, request.workflow_id, version)
    )
    if published is None:
        raise WorkflowUnavailable
    definition = Definition.model_validate(published.definition)
    trigger = definition.trigger
    if trigger.type != request.kind:
        raise SubmissionConflict
    if isinstance(trigger, Webhook) and trigger.event_type != request.event_type:
        raise MappingError("event_type")
    if request.gateway:
        if isinstance(definition.steps[0].operation, PaymentLookup):
            GatewayPayment.model_validate(request.event)
        else:
            if set(request.event) != {"order_id"}:
                raise ValueError("Expected an order ID")
            OrderId.model_validate({"PurchaseOrderID": request.event["order_id"]})
    for step in definition.steps:
        validate_record(request.event, step.mapping.source_schema, "source")

    if object_id:
        # Only the winner writes. A lost commit response must never cause us
        # to delete an object that PostgreSQL might already reference.
        if settings.azure:
            await managed.input_object(
                settings.azure, tenant, object_id, len(content), digest, content=content
            )
        else:
            await asyncio.to_thread(
                payloads.save_input,
                settings.local_storage_path,
                tenant,
                object_id,
                content,
                digest,
            )

    execution = Execution(
        organization_id=tenant,
        trigger_event_id=receipt_id,
        workflow_id=request.workflow_id,
        workflow_version=version,
    )
    session.add(execution)
    await session.flush()
    if not request.gateway:
        dispatch(session, execution, execution.created_at)
        await session.flush()
    return execution
