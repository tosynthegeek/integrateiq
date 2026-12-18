"""Rule revisions and durable, mutually exclusive submissions."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4, uuid7

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.modules.connections.service import (
    ConnectionConfig,
    MissingConnection,
    validate_revisions,
)
from integrateiq.modules.executions.service import database_time
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.reconciliation.models import RuleVersion, Run
from integrateiq.modules.reconciliation.schemas import Definition, Report
from integrateiq.modules.workflows.models import WorkflowVersion
from integrateiq.modules.workflows.schemas import Definition as Workflow
from integrateiq.modules.workflows.schemas import WorkflowStep


async def resolve(
    session: AsyncSession, tenant: UUID, spec: Definition, settings: Settings
) -> tuple[WorkflowStep, dict[tuple[UUID, int], ConnectionConfig]]:
    version = await session.get(
        WorkflowVersion, (tenant, spec.workflow_id, spec.workflow_version)
    )
    if version is None:
        raise MissingConnection
    workflow = Workflow.model_validate(version.definition)
    action = (
        "report_customers" if isinstance(spec.comparison, Report) else "sftp_upload"
    )
    step = next(
        (
            s
            for s in workflow.steps
            if s.id == spec.step_id and s.operation.type == action
        ),
        None,
    )
    if step is None:
        raise MissingConnection
    configs = await validate_revisions(session, tenant, step.pins, settings, lock=True)
    return step, configs


async def publish(
    session: AsyncSession,
    tenant: UUID,
    spec: Definition,
    settings: Settings,
    previous: RuleVersion | None = None,
) -> RuleVersion:
    # An administrator must still be able to pause a revoked destination.
    definition = spec.model_dump(mode="json")
    if not (
        previous
        and spec.interval_seconds is None
        and definition == {**previous.definition, "interval_seconds": None}
    ):
        await resolve(session, tenant, spec, settings)
    due = None
    if spec.interval_seconds:
        due = await database_time(session) + timedelta(seconds=spec.interval_seconds)
    if previous:
        previous.current = False
        previous.next_due_at = None
        await session.flush()
    rule = RuleVersion(
        organization_id=tenant,
        id=previous.id if previous else uuid4(),
        revision=previous.revision + 1 if previous else 1,
        workflow_id=spec.workflow_id,
        workflow_version=spec.workflow_version,
        definition=definition,
        next_due_at=due,
    )
    session.add(rule)
    return rule


async def submit(
    session: AsyncSession,
    rule: RuleVersion,
    now: datetime,
    key: str,
    *,
    scheduled: bool = False,
) -> Run | None:
    # The caller holds the current rule's lock. An active scan spans revisions.
    active = select(Run.id).filter_by(
        organization_id=rule.organization_id, rule_id=rule.id, finished_at=None
    )
    if await session.scalar(active):
        return None
    run = Run(
        organization_id=rule.organization_id,
        id=uuid7(),
        rule_id=rule.id,
        revision=rule.revision,
        trigger="schedule" if scheduled else "manual",
        request_key=key,
        created_at=now,
        ready_at=now,
    )
    session.add(run)
    return run


async def dispatch_due(session: AsyncSession, limit: int = 25) -> int:
    now = await database_time(session)
    rules = (
        await session.scalars(
            select(RuleVersion)
            .join(Organization, Organization.id == RuleVersion.organization_id)
            .where(Organization.status == "active", RuleVersion.next_due_at <= now)
            .order_by(RuleVersion.next_due_at, RuleVersion.id)
            .limit(limit)
            .with_for_update(of=RuleVersion, skip_locked=True)
        )
    ).all()
    for rule in rules:
        interval = timedelta(seconds=rule.definition["interval_seconds"])
        due = rule.next_due_at
        assert due is not None
        latest = due + ((now - due) // interval) * interval
        await submit(session, rule, now, latest.isoformat(), scheduled=True)
        rule.next_due_at = latest + interval
    return len(rules)
