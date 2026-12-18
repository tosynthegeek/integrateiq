from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import select

from integrateiq.connectors.base import TargetDenied
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.connections.service import MissingConnection
from integrateiq.modules.executions.service import database_time
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.reconciliation import service
from integrateiq.modules.reconciliation.models import Finding, RuleVersion, Run
from integrateiq.modules.reconciliation.schemas import (
    Definition,
    Detail,
    FindingView,
    RunStatus,
    Summary,
)
from integrateiq.modules.triggers.inputs import KEY_PATTERN

router = APIRouter(prefix="/api/v1/reconciliation", tags=["reconciliation"])
Read = Annotated[UUID, Depends(tenant_access(Permission.VIEW_OPERATIONS))]
Admin = Annotated[UUID, Depends(tenant_access(Permission.PUBLISH, write=True))]
Operator = Annotated[UUID, Depends(tenant_access(Permission.RUN_WORKFLOW, write=True))]
Limit = Annotated[int, Query(ge=1, le=100)]


async def _rule(
    session: Session,
    tenant: UUID,
    rule_id: UUID,
    *,
    lock: bool = False,
    revision: int | None = None,
) -> RuleVersion:
    query = select(RuleVersion).filter_by(organization_id=tenant, id=rule_id)
    query = query.where(
        RuleVersion.revision == revision if revision else RuleVersion.current
    )
    if lock:
        query = query.with_for_update()
    rule = await session.scalar(query)
    if rule is None:
        raise HTTPException(404, "Rule not found")
    return rule


@router.get("/rules")
async def rules(
    tenant: Read, session: Session, after: UUID | None = None, limit: Limit = 50
) -> list[Summary]:
    query = (
        select(RuleVersion)
        .filter_by(organization_id=tenant, current=True)
        .order_by(RuleVersion.id)
        .limit(limit)
    )
    if after:
        query = query.where(RuleVersion.id > after)
    return [Summary.model_validate(row) for row in await session.scalars(query)]


@router.get("/rules/{rule_id}")
async def inspect_rule(
    rule_id: UUID,
    tenant: Read,
    session: Session,
    revision: Annotated[int | None, Query(ge=1, le=2147483647)] = None,
) -> Summary:
    return Summary.model_validate(
        await _rule(session, tenant, rule_id, revision=revision)
    )


async def _save(
    body: Definition,
    tenant: Admin,
    user: CurrentUser,
    session: Session,
    request: Request,
    previous: RuleVersion | None = None,
) -> Summary:
    try:
        rule = await service.publish(
            session, tenant, body, request.app.state.settings, previous
        )
    except MissingConnection, TargetDenied:
        raise HTTPException(422, "Published step or connection unavailable") from None
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            entity_type="reconciliation_rule",
            entity_id=rule.id,
            action="reconciliation.revised" if previous else "reconciliation.created",
            changed_fields=["definition"],
            correlation_id=request.state.correlation_id,
        )
    )
    await session.commit()
    return Summary.model_validate(rule)


@router.post("/rules", status_code=201)
async def create(
    body: Definition,
    tenant: Admin,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> Summary:
    return await _save(body, tenant, user, session, request)


@router.put("/rules/{rule_id}")
async def revise(
    rule_id: UUID,
    body: Definition,
    tenant: Admin,
    user: CurrentUser,
    session: Session,
    request: Request,
    expected_revision: Annotated[int, Header(ge=1, le=2147483647)],
) -> Summary:
    prior = await _rule(session, tenant, rule_id, lock=True)
    if prior.revision != expected_revision:
        raise HTTPException(409, "Rule revision changed")
    return await _save(body, tenant, user, session, request, prior)


@router.post("/rules/{rule_id}/runs", status_code=202)
async def start(
    rule_id: UUID,
    tenant: Operator,
    user: CurrentUser,
    session: Session,
    request: Request,
    idempotency_key: Annotated[str, Header(pattern=KEY_PATTERN)],
) -> RunStatus:
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise HTTPException(422, "Expected one idempotency key")
    rule = await _rule(session, tenant, rule_id, lock=True)
    prior = await session.scalar(
        select(Run).filter_by(
            organization_id=tenant,
            rule_id=rule_id,
            trigger="manual",
            request_key=idempotency_key,
        )
    )
    if prior:
        return RunStatus.model_validate(prior)
    run = await service.submit(
        session, rule, await database_time(session), idempotency_key
    )
    if run is None:
        raise HTTPException(409, "Rule already running")
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            entity_type="reconciliation_run",
            entity_id=run.id,
            action="reconciliation.started",
            changed_fields=["status"],
            correlation_id=request.state.correlation_id,
        )
    )
    await session.commit()
    return RunStatus.model_validate(run)


@router.get("/rules/{rule_id}/runs")
async def history(
    rule_id: UUID,
    tenant: Read,
    session: Session,
    before: UUID | None = None,
    limit: Limit = 50,
) -> list[RunStatus]:
    await _rule(session, tenant, rule_id)
    query = (
        select(Run)
        .filter_by(organization_id=tenant, rule_id=rule_id)
        .order_by(Run.id.desc())
        .limit(limit)
    )
    if before:
        query = query.where(Run.id < before)
    return [RunStatus.model_validate(row) for row in await session.scalars(query)]


@router.get("/runs/{run_id}")
async def detail(
    run_id: UUID,
    tenant: Read,
    session: Session,
    limit: Limit = 50,
    after: Annotated[int, Query(ge=0, le=2147483647)] = 0,
) -> Detail:
    run = await session.get(Run, (tenant, run_id))
    if run is None:
        raise HTTPException(404, "Run not found")
    query = (
        select(Finding)
        .filter_by(organization_id=tenant, run_id=run_id)
        .where(Finding.number > after, Finding.number <= run.discrepancies)
        .order_by(Finding.number)
        .limit(limit)
    )
    items = [FindingView.model_validate(row) for row in await session.scalars(query)]
    return Detail(
        **RunStatus.model_validate(run).model_dump(),
        findings=items,
        next_after=items[-1].number
        if items and items[-1].number < run.discrepancies
        else None,
    )
