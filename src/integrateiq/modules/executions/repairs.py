"""Single-record repairs use the execution queue and never advance a sync cursor."""

import asyncio
from dataclasses import dataclass, replace
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import (
    batch,
    postgres,
    report_source,
    sftp,
    shipments,
    sqlserver,
)
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.modules.connections.service import MissingConnection
from integrateiq.modules.executions import progress, service
from integrateiq.modules.executions.models import Execution, StepExecution, TriggerEvent
from integrateiq.modules.executions.snapshot import load_event
from integrateiq.modules.incidents.models import Occurrence
from integrateiq.modules.incidents.proposals import Proposal
from integrateiq.modules.reconciliation import service as reconciliation
from integrateiq.modules.reconciliation.models import Finding, RuleVersion, Run
from integrateiq.modules.reconciliation.schemas import Definition, Report
from integrateiq.modules.workflows.models import Workflow
from integrateiq.modules.workflows.schemas import BatchImport, WorkflowStep
from integrateiq.modules.workflows.shipping import prepare_shipment


@dataclass(frozen=True)
class ReportRepair:
    source: postgres.Accounting
    target: sqlserver.Reporting
    key: batch.CustomerKey
    source_digest: str
    observed_digest: str | None

    async def apply(self) -> None:
        row = await report_source.lookup(self.source, self.key)
        if not row or row.digest != self.source_digest:
            raise ValueError
        await self.target.repair(row, self.observed_digest)


@dataclass(frozen=True)
class FileRepair:
    target: sftp.Logistics
    shipment: shipments.Shipment

    async def restore(self, attempt: int) -> bool:
        # After a lost reply or lease only read back proof. A downstream
        # consumer may already have collected a successfully published file.
        if attempt == 1:
            try:
                await self.target.upload(self.shipment)
                return True
            except sftp.NotPublished:
                raise ValueError from None
            except OSError:
                pass
        try:
            proof = await self.target.observe(
                [shipments.Key(order_id=self.shipment.order_id)]
            )
            return proof.get(self.shipment.order_id) == self.shipment.digest
        except OSError, sftp.AccessDenied, TargetDenied:
            return False


async def _shipment(
    db: AsyncSession,
    settings: Settings,
    step: WorkflowStep,
    finding: Finding,
    rule: Definition,
) -> shipments.Shipment:
    tenant = finding.organization_id
    source = await db.get(Execution, (tenant, UUID(finding.evidence["execution_id"])))
    if (
        not source
        or source.workflow_id != rule.workflow_id
        or source.workflow_version != rule.workflow_version
    ):
        raise ValueError
    receipt = await db.get(TriggerEvent, (tenant, source.trigger_event_id))
    if not receipt:
        raise ValueError
    outputs = {
        s.step_id: s.output
        for s in await db.scalars(
            select(StepExecution).filter_by(
                organization_id=tenant, execution_id=source.id, status="succeeded"
            )
        )
        if s.output
    }
    row = prepare_shipment(step, await load_event(receipt, settings), outputs)
    if (
        not isinstance(row, shipments.Shipment)
        or row.order_id != finding.record_key
        or row.digest != finding.evidence["expected_sha256"]
    ):
        raise ValueError
    return row


async def prepare(
    db: AsyncSession, settings: Settings, link: Occurrence, workflow: UUID, version: int
) -> tuple[WorkflowStep, ReportRepair | FileRepair]:
    tenant = link.organization_id
    scan = await db.get(Run, (tenant, link.run_id))
    finding = await db.get(Finding, (tenant, link.run_id, link.finding_number))
    if not scan or scan.status != "completed" or not finding:
        raise ValueError
    rule = await db.get(
        RuleVersion,
        (tenant, scan.rule_id, scan.revision),
        with_for_update={"read": True},
    )
    if (
        not rule
        or not rule.current
        or (rule.workflow_id, rule.workflow_version) != (workflow, version)
    ):
        raise ValueError
    if await db.scalar(
        select(Run.id)
        .filter_by(organization_id=tenant, rule_id=rule.id)
        .where(Run.id > scan.id)
        .limit(1)
    ):
        raise ValueError
    spec = Definition.model_validate(rule.definition)
    step, configs = await reconciliation.resolve(db, tenant, spec, settings)
    target = configs[step.connection_id, step.connection_revision]
    if isinstance(spec.comparison, Report):
        op = step.operation
        assert isinstance(op, BatchImport) and isinstance(
            target, sqlserver.SqlServerConfig
        )
        source = configs[op.source_id, op.source_revision]
        assert isinstance(source, postgres.PostgresConfig)
        evidence = finding.evidence
        if (
            finding.kind not in ("missing", "late", "mismatch")
            or "source_digest" not in evidence
        ):
            raise ValueError
        if finding.kind != "missing" and (
            not evidence.get("observed_digest")
            or evidence["observed_at"] > evidence["expected_at"]
        ):
            raise ValueError
        return step, ReportRepair(
            postgres.Accounting(source, tenant, settings),
            sqlserver.Reporting(target, tenant, settings),
            batch.CustomerKey(
                partition=spec.comparison.partition, customer_id=finding.record_key
            ),
            evidence["source_digest"],
            evidence.get("observed_digest"),
        )
    if finding.kind != "missing" or not isinstance(target, sftp.SftpConfig):
        raise ValueError
    return step, FileRepair(
        sftp.Logistics(target, tenant, settings),
        await _shipment(db, settings, step, finding, spec),
    )


async def enqueue(
    db: AsyncSession, proposal: Proposal, actor: UUID, correlation: UUID
) -> Execution:
    data = proposal.id.bytes
    receipt = TriggerEvent(
        organization_id=proposal.organization_id,
        id=uuid4(),
        kind="repair",
        trigger_id=proposal.id,
        event_key=str(proposal.id),
        actor_id=actor,
        correlation_id=correlation,
        input_bytes=data,
        input_size=len(data),
        input_hash=sha256(data).digest(),
    )
    db.add(receipt)
    await db.flush()
    run = Execution(
        organization_id=proposal.organization_id,
        workflow_id=proposal.workflow_id,
        workflow_version=proposal.target_version,
        trigger_event_id=receipt.id,
    )
    db.add(run)
    await db.flush()
    service.dispatch(db, run, await service.database_time(db))
    return run


async def execute(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    claim: service.Claim,
    key: UUID,
) -> service.Result:
    tenant = claim.message.organization_id
    evidence = None
    try:
        async with sessions.begin() as db:
            plan = await db.get(Proposal, (tenant, key))
            if (
                not plan
                or plan.execution_id != claim.message.execution_id
                or plan.kind != "repair"
            ):
                raise ValueError
            workflow = await db.get(
                Workflow, (tenant, plan.workflow_id), with_for_update={"read": True}
            )
            link = await db.get(Occurrence, (tenant, plan.incident_id, plan.occurrence))
            if (
                not workflow
                or workflow.published_version != plan.target_version
                or not link
            ):
                raise ValueError
            step, job = await prepare(
                db, settings, link, plan.workflow_id, plan.target_version
            )
            run, now = await service.owned(db, claim)
            policy = await service.retry_policy(db, run)
            evidence = progress.StepResult(step.id, 1, connector=step.pin[2])
            attempt = await progress.begin(
                db, run, evidence, now, policy.max_attempts, kind="batch"
            )
            if not attempt:
                return service.Result(
                    service.Outcome.FAILED,
                    error_code="retries_exhausted",
                    step=evidence,
                )
            evidence = replace(evidence, number=attempt[0])
        async with asyncio.timeout((claim.deadline - now).total_seconds()):
            if isinstance(job, FileRepair):
                if not await job.restore(attempt[0]):
                    return service.Result(
                        service.Outcome.UNKNOWN,
                        error_code="verification_inconclusive",
                        step=evidence,
                    )
            else:
                await job.apply()
        return service.Result(service.Outcome.SUCCEEDED, step=evidence)
    except (
        ValueError,
        MissingConnection,
        TargetDenied,
        sftp.AccessDenied,
        sftp.Conflict,
        postgres.Refused,
        sqlserver.Refused,
    ):
        return service.Result(
            service.Outcome.FAILED, error_code="repair_rejected", step=evidence
        )
    except OSError:
        return service.Result(
            service.Outcome.RETRY_SAFE, error_code="repair_unavailable", step=evidence
        )
