"""Inspect transport failures and requeue an unchanged, still-due dispatch."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, tuple_

from integrateiq.infrastructure.broker import DeadLetterReason
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.executions import service
from integrateiq.modules.executions.models import Execution, Outbox
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission

router = APIRouter(prefix="/api/v1/dead-letters", tags=["dead letters"])
Read = Annotated[UUID, Depends(tenant_access(Permission.VIEW_OPERATIONS))]
Redrive = Annotated[UUID, Depends(tenant_access(Permission.RECOVER, write=True))]


class Letter(BaseModel):
    id: UUID
    execution_id: UUID
    generation: int
    reason: DeadLetterReason
    deliveries: int
    recorded_at: datetime
    redriven_at: datetime | None
    can_redrive: bool


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_generation: int = Field(ge=1, le=2147483647)


def eligible(entry: Outbox, run: Execution, now: datetime) -> bool:
    return (
        entry.dead_letter_reason == DeadLetterReason.DELIVERY_LIMIT
        and entry.message_type == service.REQUESTED
        and entry.published_at is not None
        and entry.redriven_at is None
        and entry.generation == run.generation
        and entry.due_at <= now
        and run.status in ("pending", "retry_wait")
        and not run.cancel_requested
        and (run.next_attempt_at is None or run.next_attempt_at <= now)
        and (run.deadline_at is None or run.deadline_at > now)
    )


def view(entry: Outbox, run: Execution, now: datetime) -> Letter:
    assert entry.dead_lettered_at and entry.delivery_count is not None
    return Letter(
        id=entry.id,
        execution_id=entry.execution_id,
        generation=entry.generation,
        reason=DeadLetterReason(entry.dead_letter_reason),
        deliveries=entry.delivery_count,
        recorded_at=entry.dead_lettered_at,
        redriven_at=entry.redriven_at,
        can_redrive=eligible(entry, run, now),
    )


async def _find(
    session: Session, tenant: UUID, key: UUID, *, lock: bool = False
) -> Outbox:
    entry = await session.get(Outbox, (tenant, key), with_for_update=lock)
    if not entry or not entry.dead_lettered_at:
        raise HTTPException(404, "Dead letter not found")
    return entry


@router.get("")
async def history(
    tenant: Read,
    session: Session,
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[Letter]:
    query = (
        select(Outbox, Execution)
        .join(Execution)
        .where(Outbox.organization_id == tenant, Outbox.dead_lettered_at.is_not(None))
        .order_by(Outbox.dead_lettered_at.desc(), Outbox.id.desc())
        .limit(limit)
    )
    if after:
        cursor = await _find(session, tenant, after)
        query = query.where(
            tuple_(Outbox.dead_lettered_at, Outbox.id)
            < tuple_(cursor.dead_lettered_at, cursor.id)
        )
    now = await service.database_time(session)
    return [view(entry, run, now) for entry, run in await session.execute(query)]


@router.post("/{message_id}/redrive", status_code=202)
async def redrive(
    message_id: UUID,
    body: Command,
    tenant: Redrive,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> Letter:
    entry = await _find(session, tenant, message_id, lock=True)
    run = await session.get(
        Execution, (tenant, entry.execution_id), with_for_update=True
    )
    now = await service.database_time(session)
    if (
        not run
        or not eligible(entry, run, now)
        or body.expected_generation != entry.generation
    ):
        raise HTTPException(409, "Dispatch is stale or ineligible for redrive")
    # Fence late copies with a new generation. Never reset a retry budget,
    # change the pinned input, or discard an outstanding verification key.
    run.generation += 1
    entry.redriven_at = now
    service.dispatch(session, run, now)
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            action="dispatch.redriven",
            entity_id=entry.id,
            entity_type="outbox",
            changed_fields=["redriven_at", "generation"],
            correlation_id=request.state.correlation_id,
        )
    )
    await session.commit()
    return view(entry, run, now)
