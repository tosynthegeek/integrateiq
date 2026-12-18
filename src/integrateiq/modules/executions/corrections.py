"""Dry-run an approved replacement suffix against the original input and outputs."""

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.modules.executions import recovery, service
from integrateiq.modules.executions.models import Execution, StepExecution, TriggerEvent
from integrateiq.modules.executions.snapshot import load_event
from integrateiq.modules.incidents.models import Occurrence
from integrateiq.modules.workflows.models import WorkflowVersion
from integrateiq.modules.workflows.schemas import BatchImport, Definition, DryRun
from integrateiq.modules.workflows.service import preview


@dataclass
class Correction:
    source: Execution
    completed: list[StepExecution]
    plan: dict[str, Any]

    async def enqueue(
        self, db: AsyncSession, version: int, key: UUID, actor: UUID, correlation: UUID
    ) -> Execution:
        run = await recovery.linked(db, self.source, version, key)
        for step in self.completed:
            db.add(
                StepExecution(
                    organization_id=run.organization_id,
                    execution_id=run.id,
                    step_id=step.step_id,
                    position=step.position,
                    status="succeeded",
                    output=step.output,
                    attempt_count=0,
                )
            )
        recovery.audit(
            db,
            run,
            actor,
            correlation,
            "execution.corrected",
            ["replay_of", "workflow_version"],
        )
        service.dispatch(db, run, await service.database_time(db))
        return run


async def prepare(
    db: AsyncSession,
    settings: Settings,
    link: Occurrence,
    workflow: UUID,
    version: int,
    fixtures: dict[str, Any] | None,
) -> Correction:
    tenant = link.organization_id
    source = await db.get(Execution, (tenant, link.execution_id), with_for_update=True)
    if (
        not source
        or source.status != "failed"
        or source.generation != link.generation
        or source.workflow_id != workflow
        or version <= source.workflow_version
    ):
        raise recovery.Conflict
    review = await recovery.review(
        db, source, settings, "replay", version, lock=True, correction=True
    )
    if await db.scalar(
        select(Execution.id)
        .filter_by(organization_id=tenant, replay_of=source.id)
        .limit(1)
    ):
        raise recovery.Conflict
    base = await db.get(WorkflowVersion, (tenant, workflow, source.workflow_version))
    target = await db.get(WorkflowVersion, (tenant, workflow, version))
    receipt = await db.get(TriggerEvent, (tenant, source.trigger_event_id))
    if not base or not target or not receipt:
        raise recovery.Conflict
    old = Definition.model_validate(base.definition)
    new = Definition.model_validate(target.definition)
    # No reordering, replacing operations, skipping a failed step, or replaying
    # checkpointed batches. Preserve the exact dependency chain up to failure.
    rows = list(
        await db.scalars(
            select(StepExecution)
            .filter_by(organization_id=tenant, execution_id=source.id)
            .order_by(StepExecution.position)
        )
    )
    start = len(rows) - 1
    if (
        start < 0
        or rows[-1].status != "failed"
        or len(rows) > len(old.steps)
        or len(new.steps) != len(old.steps)
        or old.trigger != new.trigger
    ):
        raise recovery.Conflict
    for i, (before, after) in enumerate(zip(old.steps, new.steps, strict=True)):
        if (
            before.id != after.id
            or before.operation != after.operation
            or isinstance(after.operation, BatchImport)
        ):
            raise recovery.Conflict
        if i <= start and (rows[i].step_id != after.id or rows[i].position != i + 1):
            raise recovery.Conflict
        if i < start and (
            before != after or rows[i].status != "succeeded" or rows[i].output is None
        ):
            raise recovery.Conflict
    if old.steps[start] == new.steps[start] or (
        new.steps[start].write_action and rows[-1].attempt_count
    ):
        # A prior write reservation needs a separate disposition.
        raise recovery.Conflict
    outputs = {
        row.step_id: row.output for row in rows[:start] if row.output is not None
    }
    if fixtures is not None:
        request = DryRun(
            expected_revision=target.draft_revision,
            event=await load_event(receipt, settings),
            fixtures=fixtures,
        )
        steps = preview(new, request, completed=outputs)
        if steps[0].status != "passed":
            raise recovery.Conflict
    proof = json.dumps(
        [base.definition, target.definition, receipt.input_hash.hex(), outputs],
        sort_keys=True,
    ).encode()
    return Correction(
        source,
        rows[:start],
        {
            "base_version": source.workflow_version,
            "carried": list(outputs),
            "start_step": new.steps[start].id,
            "writes": [
                w.model_dump(mode="json")
                for w in review.writes
                if w.step_id not in outputs
            ],
            "proof": sha256(proof).hexdigest(),
        },
    )
