"""Record new evidence under the source lock, in the same transaction."""

from dataclasses import asdict, dataclass
from datetime import timedelta
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.executions.models import Execution, StepAttempt
from integrateiq.modules.incidents.models import (
    Alert,
    AlertPolicy,
    Incident,
    Occurrence,
)
from integrateiq.modules.reconciliation.models import Finding
from integrateiq.modules.reconciliation.schemas import Definition

# Never use partner messages, arbitrary mapping paths or exception text as labels.
_CODES = frozenset(
    """
    permanent repair_rejected repair_unavailable
    organization_disabled deadline_exceeded retries_exhausted
    verification_unavailable verification_interrupted verification_mismatch
    verification_inconclusive cancelled_during_verification write_unconfirmed
    write_rejected write_access_denied write_not_sent effect_conflict
    effect_retry_pending invalid_order
    connection_unavailable missing_snapshot invalid_snapshot invalid_checkpoint
    checkpoint_changed target_denied soap_fault soap_contract_mismatch
    invalid_soap_response
    order_not_found soap_unreachable unreachable timeout rate_limited temporary_http
    unexpected_http_status invalid_response response_too_large payment_id_mismatch
    amount_mismatch currency_mismatch payment_not_paid report_not_found
    invalid_ledger_entry ledger_entry_not_found ledger_unreachable shipment_not_found
    invalid_shipment sftp_unreachable import_rejected import_unavailable
    invalid_import_page invalid_customer source target required conversion assertion
    expected_records expected_scalar list_limit
""".split()
)


class Policy(BaseModel):
    model_config = ConfigDict(from_attributes=True, strict=True, extra="forbid")
    threshold: int = Field(default=5, ge=1, le=10000)
    window_seconds: int = Field(default=600, ge=1, le=86400)
    cooldown_seconds: int = Field(default=900, ge=1, le=604800)


async def policy(session: AsyncSession, tenant: UUID) -> Policy:
    row = await session.get(AlertPolicy, tenant)
    return Policy.model_validate(row) if row else Policy()


@dataclass(frozen=True)
class Signature:
    organization_id: UUID
    workflow_id: UUID
    workflow_version: int
    step_id: str | None
    connector: str | None
    category: str
    code: str


async def failure(
    session: AsyncSession,
    run: Execution,
    step_id: str | None = None,
    connector: str | None = None,
) -> Signature:
    if step_id is None:
        # Expiry or cancellation during verification has no new step result.
        last = (
            await session.execute(
                select(StepAttempt.step_id, StepAttempt.connector)
                .filter_by(organization_id=run.organization_id, execution_id=run.id)
                .where(
                    StepAttempt.status.in_(("interrupted", "failed", "outcome_unknown"))
                )
                .order_by(StepAttempt.started_at.desc())
                .limit(1)
            )
        ).first()
        if last:
            step_id, connector = last
    code = run.failure_code or "other"
    return Signature(
        run.organization_id,
        run.workflow_id,
        run.workflow_version,
        step_id,
        connector,
        "outcome_unknown" if run.status == "outcome_unknown" else "failure",
        code if code in _CODES else "other",
    )


async def findings(
    session: AsyncSession, rule: Definition, connector: str, rows: list[Finding]
) -> None:
    # A page can contain multiple kinds. Acquire group locks in a stable order.
    await session.flush()
    for kind in sorted({row.kind for row in rows}):
        group = Signature(
            rows[0].organization_id,
            rule.workflow_id,
            rule.workflow_version,
            rule.step_id,
            connector,
            "reconciliation",
            kind,
        )
        await record(session, group, [row for row in rows if row.kind == kind])


async def record(
    session: AsyncSession, signature: Signature, source: Execution | list[Finding]
) -> None:
    """The caller holds the execution or reconciliation run lock through commit."""
    tenant = signature.organization_id
    previous = select(Occurrence).where(Occurrence.organization_id == tenant)
    if isinstance(source, Execution):
        if await session.scalar(
            previous.filter_by(execution_id=source.id, generation=source.generation)
        ):
            return
        links = [Occurrence(execution_id=source.id, generation=source.generation)]
    else:
        existing = set(
            await session.scalars(
                previous.with_only_columns(Occurrence.finding_number).where(
                    Occurrence.run_id == source[0].run_id,
                    Occurrence.finding_number.in_([row.number for row in source]),
                )
            )
        )
        links = [
            Occurrence(run_id=row.run_id, finding_number=row.number)
            for row in source
            if row.number not in existing
        ]
        if not links:
            return

    key = asdict(signature)
    await session.execute(
        insert(Incident)
        .values(
            **key,
            first_seen_at=func.statement_timestamp(),
            last_seen_at=func.statement_timestamp(),
        )
        .on_conflict_do_nothing(constraint="uq_incident_signature")
    )
    incident = (
        await session.scalars(
            select(Incident)
            .filter_by(**key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
    if not incident.occurrence_count:
        incident.first_seen_at = now
    if incident.status == "resolved":
        incident.status = "open"
    incident.last_seen_at = now
    incident.revision += 1
    for link in links:
        incident.occurrence_count += 1
        link.number = incident.occurrence_count
        link.organization_id = tenant
        link.incident_id = incident.id
        link.seen_at = now
    session.add_all(links)
    await session.flush()
    await _alert(session, incident, await policy(session, tenant))


async def _alert(session: AsyncSession, incident: Incident, config: Policy) -> None:
    now = incident.last_seen_at
    if incident.occurrence_count < config.threshold or (
        incident.last_alert_at
        and now - incident.last_alert_at < timedelta(seconds=config.cooldown_seconds)
    ):
        return
    # Bound the range scan even during a sustained outage.
    enough = await session.scalar(
        select(Occurrence.number)
        .where(
            Occurrence.organization_id == incident.organization_id,
            Occurrence.incident_id == incident.id,
            Occurrence.seen_at > now - timedelta(seconds=config.window_seconds),
            Occurrence.seen_at <= now,
        )
        .offset(config.threshold - 1)
        .limit(1)
    )
    if enough is not None:
        incident.last_alert_at = now
        session.add(
            Alert(
                organization_id=incident.organization_id,
                incident_id=incident.id,
                number=incident.occurrence_count,
                created_at=now,
                **config.model_dump(),
            )
        )
