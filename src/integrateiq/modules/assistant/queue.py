"""One attempt per request. Timeout, worker loss and stale evidence fail closed."""

import asyncio
from datetime import timedelta
from hashlib import sha256
from time import monotonic
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.modules.assistant import diagnosis, documents, evidence, provider
from integrateiq.modules.assistant.models import Diagnosis
from integrateiq.modules.executions.service import database_time
from integrateiq.modules.identity import service
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.incidents.models import Incident

TIME_LIMIT = 15
type Sessions = async_sessionmaker[AsyncSession]


def configuration(settings: Settings) -> str:
    target = settings.chat_target
    remote = settings.retrieval_backend == "azure"
    # Preserve existing Azure and fixture fingerprints. A separate embedding
    # endpoint matters only if it isn't already the inference endpoint.
    fields = [
        diagnosis.PROMPT_VERSION,
        settings.ai_backend,
        settings.retrieval_backend,
        target.endpoint if target else None,
        target.model if target else None,
        settings.azure_openai_embedding_deployment if remote else None,
        settings.azure_search_endpoint if remote else None,
        settings.azure_search_index if remote else None,
    ]
    if remote and target and target.endpoint != settings.azure_openai_endpoint:
        fields.append(settings.azure_openai_endpoint)
    return sha256(repr(tuple(fields)).encode()).hexdigest()


async def valid(
    db: AsyncSession, settings: Settings, job: Diagnosis
) -> Incident | None:
    tenant = job.organization_id
    try:
        await service.require_organization_permission(
            db, job.requested_by, tenant, Permission.DIAGNOSE
        )
    except service.OrganizationUnavailable, service.PermissionDenied:
        return None
    incident = await db.get(Incident, (tenant, job.incident_id))
    if (
        not incident
        or incident.revision != job.revision
        or job.configuration != configuration(settings)
        or job.corpus != await documents.corpus(db, tenant)
    ):
        return None
    return incident


async def claim(sessions: Sessions, settings: Settings) -> tuple[UUID, UUID] | None:
    async with sessions.begin() as db:
        other = aliased(Diagnosis)
        busy = (
            select(other.id)
            .where(
                other.organization_id == Diagnosis.organization_id,
                other.status == "running",
                other.lease_until > func.now(),
            )
            .exists()
        )
        job = await db.scalar(
            select(Diagnosis)
            .where(
                ((Diagnosis.status == "pending") & ~busy)
                | (Diagnosis.lease_until <= func.now())
            )
            .order_by(Diagnosis.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if not job:
            return None
        key = (job.organization_id, job.id)
        if job.status == "running":
            job.status = "failed"
            job.lease_until = None
            return key
        # Two pollers can see different rows before either claim is committed.
        if not await db.scalar(
            select(
                func.pg_try_advisory_xact_lock(
                    func.hashtextextended("diagnose:" + str(job.organization_id), 0)
                )
            )
        ):
            return None
        if await db.scalar(
            select(Diagnosis.id)
            .filter_by(organization_id=job.organization_id, status="running")
            .limit(1)
        ):
            return None
        if not await valid(db, settings, job):
            job.status = "stale"
            return key
        job.status = "running"
        job.lease_until = func.clock_timestamp() + timedelta(seconds=TIME_LIMIT + 15)
        return key


async def process(sessions: Sessions, settings: Settings) -> bool:
    if settings.ai_backend == "disabled":
        return False
    key = await claim(sessions, settings)
    if not key:
        return False
    tenant, _ = key
    started = monotonic()
    result = None
    tokens = None
    status = "failed"
    async with sessions() as db:
        job = await db.get(Diagnosis, key)
        if not job or job.status != "running":
            return True
        incident = await valid(db, settings, job)
        bundle = await evidence.collect(db, incident) if incident else None
        if bundle and settings.retrieval_backend == "postgres":
            bundle.documents.extend(await documents.search(db, tenant, bundle.query))
    if bundle:
        try:
            async with asyncio.timeout(TIME_LIMIT):
                cost = 0
                if settings.retrieval_backend == "azure":
                    from integrateiq.modules.assistant.azure import retrieve

                    passages, cost = await retrieve(
                        settings, sessions, tenant, bundle.query
                    )
                    bundle.documents.extend(passages)
                async with sessions() as db:
                    current = await valid(db, settings, job)
                if current:
                    with telemetry.span("ai.diagnose"):
                        answer, usage = await provider.assess(settings, bundle)
                    tokens = usage + cost
                    telemetry.count("ai.tokens", tokens)
                    result = diagnosis.validate(bundle, answer)
                    status = (
                        "abstained"
                        if result["category"] == "insufficient_evidence"
                        else "complete"
                    )
        except Exception:
            # SDK errors may contain prompts. Never log or store them.
            status = "failed"
            result = None
    async with sessions.begin() as db:
        row = await db.get(Diagnosis, key, with_for_update=True)
        if not row or row.status != "running":
            return True
        if not await valid(db, settings, row):
            status, result = "stale", None
        elif not row.lease_until or row.lease_until <= await database_time(db):
            status, result = "failed", None
        row.lease_until = None
        row.latency_ms = int((monotonic() - started) * 1000)
        row.status, row.result, row.tokens = status, result, tokens
        telemetry.count("ai.diagnoses", outcome=status)
    return True
