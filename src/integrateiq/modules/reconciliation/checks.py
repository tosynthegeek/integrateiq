"""Collect one bounded page of source evidence and read the matching destination."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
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
from integrateiq.modules.connections.service import ConnectionConfig
from integrateiq.modules.executions.models import (
    BusinessEffect,
    Execution,
    StepAttempt,
    TriggerEvent,
)
from integrateiq.modules.executions.snapshot import load_event
from integrateiq.modules.reconciliation import compare
from integrateiq.modules.reconciliation.compare import Difference
from integrateiq.modules.reconciliation.schemas import Definition, Report
from integrateiq.modules.workflows.schemas import BatchImport, WorkflowStep


@dataclass(frozen=True)
class Page:
    checked: int
    findings: list[Difference]
    continuation: dict[str, Any] | None = None


@dataclass(frozen=True)
class Check:
    tenant: UUID
    rule: Definition
    cutoff: datetime
    cursor: dict[str, Any]
    step: WorkflowStep
    configs: dict[tuple[UUID, int], ConnectionConfig]

    async def read(
        self, sessions: async_sessionmaker[AsyncSession], settings: Settings
    ) -> Page:
        target = self.configs[self.step.connection_id, self.step.connection_revision]
        spec = self.rule.comparison
        if isinstance(spec, Report):
            op = self.step.operation
            assert isinstance(op, BatchImport)
            source = self.configs[op.source_id, op.source_revision]
            assert isinstance(source, postgres.PostgresConfig)
            assert isinstance(target, sqlserver.SqlServerConfig)
            return await self._customers(
                spec,
                postgres.Accounting(source, self.tenant, settings),
                sqlserver.Reporting(target, self.tenant, settings),
            )
        assert isinstance(target, sftp.SftpConfig)
        return await self._shipments(
            sessions, sftp.Logistics(target, self.tenant, settings)
        )

    async def _customers(
        self, spec: Report, source: postgres.Accounting, target: sqlserver.Reporting
    ) -> Page:
        after = (self.cursor.get("time", 0), self.cursor.get("key", ""))
        page = await report_source.page(
            source,
            batch.Partition(partition=spec.partition),
            batch.Window(after, int(self.cutoff.timestamp()), self.rule.batch_size),
        )
        expected = []
        differences = []
        for row in page.rows:
            if row.value is None:
                differences.append(
                    Difference(
                        row.position[1],
                        "unverifiable",
                        {"reason": "invalid_source", "expected_at": row.position[0]},
                    )
                )
            else:
                assert isinstance(row.value, batch.Customer)
                expected.append(row.value)
        observed: dict[str, list[batch.Customer]] | None = {
            row.customer_id: [] for row in expected
        }
        try:
            for actual in await target.observe(list(expected)):
                if (
                    actual.customer_id not in observed
                    or actual.partition != spec.partition
                ):
                    raise sqlserver.Refused
                observed[actual.customer_id].append(actual)
        except OSError, sqlserver.Refused, TargetDenied:
            observed = None
        for item in expected:
            if diff := compare.customer(
                spec, item, None if observed is None else observed[item.customer_id]
            ):
                differences.append(diff)
        continuation = None
        if page.more:
            stamp, key = page.rows[-1].position
            continuation = {"time": stamp, "key": key}
        return Page(len(page.rows), differences, continuation)

    async def _shipments(
        self, sessions: async_sessionmaker[AsyncSession], target: sftp.Logistics
    ) -> Page:
        # Multiple submissions may reuse the same confirmed delivery. Compare it once.
        query = (
            select(
                BusinessEffect.operation_key,
                BusinessEffect.business_key_hash,
                BusinessEffect.request_hash,
                Execution.id.label("execution_id"),
                Execution.trigger_event_id,
            )
            .select_from(BusinessEffect)
            .join(StepAttempt)
            .join(
                Execution,
                (Execution.organization_id == StepAttempt.organization_id)
                & (Execution.id == StepAttempt.execution_id),
            )
            .where(
                BusinessEffect.organization_id == self.tenant,
                BusinessEffect.operation == sftp.UPLOAD,
                BusinessEffect.destination_id == sftp.DESTINATION,
                BusinessEffect.status == "confirmed",
                Execution.workflow_id == self.rule.workflow_id,
                Execution.workflow_version == self.rule.workflow_version,
                StepAttempt.step_id == self.rule.step_id,
                StepAttempt.operation_key.is_not(None),
                StepAttempt.status == "succeeded",
                StepAttempt.finished_at <= self.cutoff,
            )
            .ext(distinct_on(StepAttempt.operation_key))
            .order_by(StepAttempt.operation_key, StepAttempt.finished_at, Execution.id)
            .limit(self.rule.batch_size + 1)
        )
        if self.cursor:
            query = query.where(StepAttempt.operation_key > UUID(self.cursor["effect"]))
        # Page narrow keys before loading potentially large trigger inputs.
        proofs = query.subquery()
        receipts = (
            select(
                proofs.c.operation_key,
                proofs.c.business_key_hash,
                proofs.c.request_hash,
                proofs.c.execution_id,
                TriggerEvent,
            )
            .join_from(
                proofs,
                TriggerEvent,
                (TriggerEvent.organization_id == self.tenant)
                & (TriggerEvent.id == proofs.c.trigger_event_id),
            )
            .order_by(proofs.c.operation_key)
        )
        async with sessions() as session:
            rows = (await session.execute(receipts)).all()
        expected = []
        differences = []
        for _, key_hash, digest, execution, receipt in rows[: self.rule.batch_size]:
            try:
                data = await load_event(receipt, target.settings)
                key = shipments.Key.model_validate({"order_id": data.get("order_id")})
                if sha256(key.order_id.encode()).digest() != key_hash:
                    raise ValueError("Wrong order")
                expected.append((key, digest.hex(), str(execution)))
            except OSError, ValueError, RecursionError:
                differences.append(
                    Difference(
                        str(execution),
                        "unverifiable",
                        {"reason": "invalid_receipt", "execution_id": str(execution)},
                    )
                )
        try:
            observed = await target.observe([key for key, _, _ in expected])
        except OSError, TargetDenied, sftp.AccessDenied:
            observed = {}
        for key, proof, execution_id in expected:
            if diff := compare.shipment(key.order_id, proof, observed, execution_id):
                differences.append(diff)
        count = min(len(rows), self.rule.batch_size)
        continuation = (
            {"effect": str(rows[count - 1][0])} if count < len(rows) else None
        )
        return Page(count, differences, continuation)
