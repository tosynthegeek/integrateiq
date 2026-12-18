"""Operator-requested diagnosis, scoped and deduplicated by evidence revision."""

from datetime import timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from integrateiq.core.config import Settings
from integrateiq.modules.assistant import diagnosis, documents, queue
from integrateiq.modules.assistant.models import Diagnosis
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.incidents.models import Incident
from integrateiq.modules.incidents.router import Action

router = APIRouter(prefix="/api/v1/incidents", tags=["diagnosis"])
Write = Annotated[UUID, Depends(tenant_access(Permission.DIAGNOSE, write=True))]


class View(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    status: str
    id: UUID | None = None
    revision: int | None = None
    occurrence: int | None = None
    deployment: str | None = None
    prompt_version: str | None = None
    latency_ms: int | None = None
    tokens: int | None = None
    result: dict[str, Any] | None = None


async def snapshot(
    db: Session, settings: Settings, tenant: UUID, key: UUID, *, lock: bool = False
) -> tuple[Incident, int, Diagnosis | None]:
    row = await db.get(Incident, (tenant, key), with_for_update=lock)
    if not row:
        raise HTTPException(404, "Incident unavailable")
    corpus = await documents.corpus(db, tenant)
    job = await db.scalar(
        select(Diagnosis)
        .filter_by(
            organization_id=tenant,
            incident_id=key,
            revision=row.revision,
            corpus=corpus,
            configuration=queue.configuration(settings),
        )
        .order_by(Diagnosis.created_at.desc())
        .limit(1)
    )
    return row, corpus, job


@router.get("/{incident_id}/diagnosis")
async def latest(
    incident_id: UUID, tenant: documents.Read, session: Session, request: Request
) -> View:
    settings = request.app.state.settings
    _, _, job = await snapshot(session, settings, tenant, incident_id)
    if settings.ai_backend == "disabled":
        return View(status="disabled")
    return View.model_validate(job) if job else View(status="idle")


@router.post("/{incident_id}/diagnose", status_code=202)
async def diagnose(
    incident_id: UUID,
    body: Action,
    tenant: Write,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> View:
    settings: Settings = request.app.state.settings
    if settings.ai_backend == "disabled":
        raise HTTPException(503, "Diagnosis disabled")
    # Serialize admission per organization, including across API replicas.
    await session.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtextextended("admit:" + str(tenant), 0))
        )
    )
    incident, corpus, job = await snapshot(
        session, settings, tenant, incident_id, lock=True
    )
    if incident.revision != body.expected_revision:
        raise HTTPException(409, "Review the latest incident")
    if job and job.status not in ("failed", "stale"):
        return View.model_validate(job)
    recent = await session.scalar(
        select(func.count())
        .select_from(Diagnosis)
        .where(
            Diagnosis.organization_id == tenant,
            Diagnosis.created_at > func.now() - timedelta(minutes=1),
        )
    )
    if recent and recent >= 10:
        raise HTTPException(429, "Diagnostic request limit reached")
    job = Diagnosis(
        organization_id=tenant,
        incident_id=incident.id,
        revision=incident.revision,
        occurrence=incident.occurrence_count,
        corpus=corpus,
        requested_by=user.id,
        deployment=(
            "fixture"
            if settings.ai_backend == "fixture"
            else settings.azure_openai_chat_deployment
        ),
        configuration=queue.configuration(settings),
        prompt_version=diagnosis.PROMPT_VERSION,
    )
    session.add(job)
    await session.flush()
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            action="diagnosis.requested",
            entity_type="diagnosis",
            entity_id=job.id,
            changed_fields=["status"],
            correlation_id=request.state.correlation_id,
        )
    )
    result = View.model_validate(job)
    await session.commit()
    return result
