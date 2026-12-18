import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from integrateiq.connectors import batch, http, postgres, shipments
from integrateiq.connectors.soap import Order, OrderId, OrderReceipt
from integrateiq.core.config import Settings
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.connections.service import validate_revisions
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.triggers.scheduling import sync_publication
from integrateiq.modules.workflows.accounting import prepare_ledger, verify_ledger
from integrateiq.modules.workflows.imports import prepare_input, verify_report
from integrateiq.modules.workflows.models import Workflow, WorkflowVersion
from integrateiq.modules.workflows.orders import prepare_order, verify_lookup
from integrateiq.modules.workflows.payment import prepare_payment, verify_payment
from integrateiq.modules.workflows.schemas import (
    BatchImport,
    CustomerPut,
    Definition,
    DryRun,
    LedgerOperation,
    PaymentOutput,
    PreviewStep,
    ReportLookup,
    ShipmentRead,
    ShipmentUpload,
    SoapOperation,
)
from integrateiq.modules.workflows.shipping import prepare_shipment, verify_shipment


def audit(
    session: AsyncSession,
    workflow: Workflow,
    actor: UUID,
    correlation_id: UUID,
    action: str,
    field: str,
) -> None:
    session.add(
        AuditEvent(
            organization_id=workflow.organization_id,
            actor_id=actor,
            action=action,
            entity_type="workflow",
            entity_id=workflow.id,
            changed_fields=[field],
            correlation_id=correlation_id,
        )
    )


async def create(
    session: AsyncSession, tenant: UUID, name: str, actor: UUID, correlation_id: UUID
) -> Workflow:
    workflow = Workflow(organization_id=tenant, name=name)
    session.add(workflow)
    await session.flush()
    audit(session, workflow, actor, correlation_id, "workflow.created", "name")
    return workflow


async def validate_connections(
    session: AsyncSession,
    workflow: Workflow,
    definition: Definition,
    settings: Settings,
    *,
    lock: bool,
) -> None:
    pins = {pin for step in definition.steps for pin in step.pins}
    configs = await validate_revisions(
        session, workflow.organization_id, pins, settings, lock=lock
    )
    for step in definition.steps:
        op = step.operation
        if isinstance(op, (BatchImport, CustomerPut)):
            pin = op.source_pin if isinstance(op, BatchImport) else step.pin
            config = configs[pin[0], pin[1]]
            if (
                isinstance(config, http.HttpConfig)
                and config.base_url not in http.LOCAL_ORIGINS
            ):
                raise http.TargetDenied


def save_draft(
    session: AsyncSession,
    workflow: Workflow,
    definition: Definition,
    actor: UUID,
    correlation_id: UUID,
) -> None:
    snapshot = definition.model_dump(mode="json", by_alias=True)
    # JSON distinguishes true from 1, even though Python dict equality does not.
    if json.dumps(snapshot, sort_keys=True) == json.dumps(
        workflow.draft, sort_keys=True
    ):
        return
    workflow.draft = snapshot
    flag_modified(workflow, "draft")
    workflow.draft_revision += 1
    audit(session, workflow, actor, correlation_id, "workflow.draft_saved", "draft")


async def publish(
    session: AsyncSession,
    workflow: Workflow,
    definition: Definition,
    actor: UUID,
    correlation_id: UUID,
) -> WorkflowVersion:
    # The caller holds the workflow row lock. Repeating the same publication
    # returns its original version and does not create another audit entry.
    latest = None
    if workflow.published_version:
        latest = await session.get(
            WorkflowVersion,
            (workflow.organization_id, workflow.id, workflow.published_version),
        )
        if latest is not None and latest.draft_revision == workflow.draft_revision:
            return latest

    workflow.published_version += 1
    version = WorkflowVersion(
        organization_id=workflow.organization_id,
        workflow_id=workflow.id,
        version=workflow.published_version,
        draft_revision=workflow.draft_revision,
        definition=definition.model_dump(mode="json", by_alias=True),
    )
    session.add(version)
    audit(
        session,
        workflow,
        actor,
        correlation_id,
        "workflow.published",
        "published_version",
    )
    await session.flush()
    await sync_publication(
        session, version, latest.definition["trigger"] if latest else None
    )
    return version


def preview(
    definition: Definition,
    request: DryRun,
    *,
    completed: dict[str, dict[str, Any]] | None = None,
) -> list[PreviewStep]:
    """Use only the caller's event and step fixtures. No session or transport."""
    outputs = dict(completed or {})
    remaining = definition.steps[len(outputs) :]
    if request.fixtures.keys() - {step.id for step in remaining}:
        raise MappingError("unknown_fixture")
    results: list[PreviewStep] = []
    for step in remaining:
        fixture = request.fixtures.get(step.id)
        if isinstance(step.operation, (BatchImport, CustomerPut, ReportLookup)):
            if step.write_action and fixture is not None:
                raise MappingError("unexpected_write_fixture", step.id)
            mapped = prepare_input(step, request.event, outputs)
            if mapped is None:
                results.append(PreviewStep(id=step.id, status="skipped"))
            else:
                results.append(
                    PreviewStep(id=step.id, status="passed", mapped_input=mapped)
                )
                if isinstance(mapped, batch.Customer):
                    outputs[step.id] = {"external_reference": mapped.key}
                elif isinstance(mapped, batch.CustomerKey):
                    if not isinstance(fixture, batch.Customer):
                        raise MappingError("missing_fixture", step.id)
                    outputs[step.id] = verify_report(
                        step, request.event, outputs, mapped, fixture
                    )
            continue
        if isinstance(
            step.operation,
            (SoapOperation, LedgerOperation, ShipmentRead, ShipmentUpload),
        ):
            if isinstance(step.operation, (ShipmentRead, ShipmentUpload)):
                model = prepare_shipment(step, request.event, outputs)
            elif isinstance(step.operation, LedgerOperation):
                model = prepare_ledger(step, request.event, outputs)
            else:
                prepared = prepare_order(step, request.event, outputs)
                model = prepared[0] if prepared else None
            if model is None:
                results.append(PreviewStep(id=step.id, status="skipped"))
                continue
            if isinstance(model, (Order, postgres.Entry, shipments.Shipment)):
                if fixture is not None:
                    raise MappingError("unexpected_write_fixture", step.id)
                placeholder = (
                    str(UUID(int=0)) if isinstance(model, postgres.Entry) else "preview"
                )
                outputs[step.id] = {"external_reference": placeholder}
            elif isinstance(model, (shipments.Key, shipments.Filter)) and isinstance(
                fixture, (shipments.Listing, shipments.Shipment)
            ):
                outputs[step.id] = verify_shipment(
                    step, request.event, outputs, model, fixture
                )
            elif isinstance(model, postgres.LedgerKey) and isinstance(
                fixture, postgres.Record
            ):
                outputs[step.id] = verify_ledger(step, request.event, outputs, fixture)
            elif isinstance(model, OrderId) and isinstance(fixture, OrderReceipt):
                outputs[step.id] = verify_lookup(step, request.event, outputs, fixture)
            else:
                raise MappingError("missing_fixture", step.id)
            results.append(PreviewStep(id=step.id, status="passed", mapped_input=model))
            continue
        payment = prepare_payment(step, request.event, outputs)
        if payment is None:
            results.append(PreviewStep(id=step.id, status="skipped"))
            continue
        if not isinstance(fixture, PaymentOutput):
            raise MappingError("missing_fixture", step.id)
        outputs[step.id] = verify_payment(step, request.event, outputs, fixture)
        results.append(PreviewStep(id=step.id, status="passed", mapped_input=payment))
    return results
