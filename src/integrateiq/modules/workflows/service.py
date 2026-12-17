import json
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from integrateiq.core.config import Settings
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.connections.service import validate_rest_revisions
from integrateiq.modules.mapping import MappingError, check_output, prepare
from integrateiq.modules.workflows.models import Workflow, WorkflowVersion
from integrateiq.modules.workflows.schemas import (
    Definition,
    DryRun,
    PaymentInput,
    PreviewStep,
)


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
    pins = {(step.connection_id, step.connection_revision) for step in definition.steps}
    await validate_rest_revisions(
        session, workflow.organization_id, pins, settings, lock=lock
    )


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
    return version


def preview(definition: Definition, request: DryRun) -> list[PreviewStep]:
    """Use only the caller's event and step fixtures. No session or transport."""
    if request.fixtures.keys() - {step.id for step in definition.steps}:
        raise MappingError("unknown_fixture")
    outputs = {}
    results: list[PreviewStep] = []
    for step in definition.steps:
        mapped = prepare(step, request.event, outputs)
        if mapped is None:
            results.append(PreviewStep(id=step.id, status="skipped"))
            continue
        try:
            payment = PaymentInput.model_validate(mapped)
        except ValidationError:
            raise MappingError("invalid_payment_id", step.id) from None
        fixture = request.fixtures.get(step.id)
        if fixture is None:
            raise MappingError("missing_fixture", step.id)
        output = fixture.model_dump()
        check_output(step, request.event, outputs, output)
        outputs[step.id] = output
        results.append(PreviewStep(id=step.id, status="passed", mapped_input=payment))
    return results
