"""Keep timer advancement and scheduled submission in one database transaction."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.modules.executions.models import Execution
from integrateiq.modules.executions.service import database_time
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.triggers import service
from integrateiq.modules.triggers.models import Schedule
from integrateiq.modules.triggers.timing import ScheduleTrigger
from integrateiq.modules.workflows.models import Workflow, WorkflowVersion

BATCH_SIZE = 25


async def sync_publication(
    session: AsyncSession,
    version: WorkflowVersion,
    previous: dict[str, Any] | None,
) -> None:
    """The publisher holds the workflow lock. Only cadence changes reset a timer."""
    current = version.definition["trigger"]
    was_scheduled = previous is not None and previous["type"] == "schedule"
    if not was_scheduled and current["type"] != "schedule":
        return
    key = (version.organization_id, version.workflow_id)
    timer = await session.get(Schedule, key, with_for_update=True)
    if current["type"] != "schedule":
        if timer is not None:
            await session.delete(timer)
        return

    rule = ScheduleTrigger.model_validate(current)
    if timer is None:
        timer = Schedule(organization_id=key[0], workflow_id=key[1])
        session.add(timer)
    timer.workflow_version = version.version
    if not rule.enabled:
        timer.next_due_at = None
    elif (
        timer.next_due_at is None
        or previous is None
        or any(
            previous.get(field) != current[field]
            for field in ("interval_seconds", "cron")
        )
    ):
        timer.next_due_at = rule.after(await database_time(session))


async def unfinished(session: AsyncSession, tenant: UUID, workflow: UUID) -> bool:
    query = select(Execution.id).where(
        Execution.organization_id == tenant,
        Execution.workflow_id == workflow,
        Execution.status.in_(("pending", "running", "retry_wait", "outcome_unknown")),
    )
    return bool(await session.scalar(select(query.exists())))


async def blocks_recovery(
    session: AsyncSession, source: Execution, *, lock: bool
) -> bool:
    # Resume and replay can start work outside a tick. Serialize them on the
    # same timer, including recovery of earlier versions of this workflow.
    query = (
        select(WorkflowVersion.definition["trigger"]["overlap_policy"].as_string())
        .select_from(Schedule)
        .join(WorkflowVersion)
        .where(
            Schedule.organization_id == source.organization_id,
            Schedule.workflow_id == source.workflow_id,
        )
    )
    if lock:
        query = query.with_for_update(of=Schedule)
    policy = await session.scalar(query)
    return policy == "forbid" and await unfinished(
        session, source.organization_id, source.workflow_id
    )


async def dispatch_due(session: AsyncSession, settings: Settings) -> int:
    """Claim a bounded batch. The caller commits decisions and outbox rows together."""
    now = await database_time(session)
    query = (
        select(Schedule, WorkflowVersion.definition["trigger"])
        .join(WorkflowVersion)
        .join(
            Workflow,
            (Workflow.organization_id == Schedule.organization_id)
            & (Workflow.id == Schedule.workflow_id),
        )
        .join(Organization, Organization.id == Schedule.organization_id)
        .where(Schedule.next_due_at <= now, Organization.status == "active")
        .order_by(Schedule.next_due_at, Schedule.organization_id, Schedule.workflow_id)
        .limit(BATCH_SIZE)
        .with_for_update(of=[Workflow, Schedule], skip_locked=True)
    )
    rows = (await session.execute(query)).all()
    for timer, trigger in rows:
        rule = ScheduleTrigger.model_validate(trigger)
        due = timer.next_due_at
        assert due is not None and rule.enabled
        latest, following = rule.window(due, now)
        if due < latest and rule.missed_run_policy == "skip":
            decision = "missed"
        elif rule.overlap_policy == "forbid" and await unfinished(
            session, timer.organization_id, timer.workflow_id
        ):
            decision = "overlap"
        else:
            # There is exactly one schedule per workflow. Its stable ID and
            # UTC due time identify the occurrence across publications.
            await service.accept(
                session,
                settings,
                service.Submission(
                    tenant=timer.organization_id,
                    workflow_id=timer.workflow_id,
                    key=latest.isoformat(timespec="microseconds").replace(
                        "+00:00", "Z"
                    ),
                    event=rule.event,
                    correlation_id=uuid4(),
                    expected_version=timer.workflow_version,
                    scheduled=True,
                ),
            )
            decision = "coalesced" if due < latest else "dispatched"
        timer.last_decision = decision
        timer.last_due_at = latest
        timer.next_due_at = following
    return len(rows)
