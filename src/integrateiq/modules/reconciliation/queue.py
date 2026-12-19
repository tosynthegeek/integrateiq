"""PostgreSQL page leases. No partner I/O while holding a database lock."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.connectors import postgres
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.modules.connections.service import MissingConnection
from integrateiq.modules.executions.service import database_time
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.incidents import service as incidents
from integrateiq.modules.reconciliation import service
from integrateiq.modules.reconciliation.checks import Check, Page
from integrateiq.modules.reconciliation.models import Finding, RuleVersion, Run
from integrateiq.modules.reconciliation.schemas import Definition


@dataclass(frozen=True)
class Claim:
    run_id: UUID
    token: UUID
    check: Check


def _fail(run: Run, now: datetime, code: str) -> None:
    run.status = "failed"
    run.error_code = code
    run.finished_at = now
    run.lease = None


async def claim(session: AsyncSession, settings: Settings) -> Claim | None:
    now = await database_time(session)
    row = (
        await session.execute(
            select(Run, RuleVersion.definition, Organization.status)
            .select_from(Run)
            .join(RuleVersion)
            .join(Organization, Organization.id == Run.organization_id)
            .where(Run.finished_at.is_(None), Run.ready_at <= now)
            .order_by(Run.ready_at, Run.id)
            .limit(1)
            .with_for_update(skip_locked=True, of=Run)
        )
    ).one_or_none()
    if row is None:
        return None
    run, config, status = row
    if status != "active":
        _fail(run, now, "organization_disabled")
        return None
    if run.attempts >= 3:
        _fail(run, now, "lease_exhausted")
        return None
    try:
        spec = Definition.model_validate(config)
        step, configs = await service.resolve(
            session, run.organization_id, spec, settings
        )
    except MissingConnection, TargetDenied, ValueError:
        _fail(run, now, "connection_unavailable")
        return None
    token = uuid4()
    run.lease = token
    run.attempts += 1
    run.status = "running"
    run.ready_at = now + timedelta(seconds=60)
    cutoff = run.created_at - timedelta(seconds=spec.grace_seconds)
    return Claim(
        run.id,
        token,
        Check(run.organization_id, spec, cutoff, run.cursor, step, configs),
    )


async def finish(session: AsyncSession, owner: Claim, page: Page | None) -> bool:
    run = await session.get(
        Run, (owner.check.tenant, owner.run_id), with_for_update=True
    )
    now = await database_time(session)
    if run is None or run.lease != owner.token or run.ready_at <= now:
        return False
    if page is None:
        _fail(run, now, "source_unverifiable")
        return True
    run.checked += page.checked
    findings: list[Finding] = []
    for difference in page.findings:
        run.discrepancies += 1
        findings.append(
            Finding(
                organization_id=run.organization_id,
                run_id=run.id,
                number=run.discrepancies,
                record_key=difference.key,
                kind=difference.kind,
                evidence=difference.evidence,
            )
        )
    if findings:
        telemetry.count("reconciliation.discrepancies", len(findings))
        session.add_all(findings)
        await incidents.findings(
            session, owner.check.rule, owner.check.step.pin[2], findings
        )
    run.cursor = page.continuation or {}
    run.lease = None
    run.ready_at = now
    run.attempts = 0
    if page.continuation is None:
        run.finished_at = now
        run.status = "completed"
    else:
        run.status = "pending"
    return True


async def process(
    sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> bool:
    async with sessions.begin() as session:
        owner = await claim(session, settings)
    if owner is None:
        return False
    try:
        async with asyncio.timeout(45):
            with telemetry.span("reconciliation.read"):
                page = await owner.check.read(sessions, settings)
    except OSError, ValueError, TargetDenied, postgres.Refused:
        page = None
    async with sessions.begin() as session:
        return await finish(session, owner, page)
