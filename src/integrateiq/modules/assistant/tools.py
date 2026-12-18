"""A single read-only dispatch point. Only the caller supplies resource IDs."""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.modules.assistant import documents, evidence
from integrateiq.modules.assistant.router import snapshot
from integrateiq.modules.executions import router as executions
from integrateiq.modules.identity import service
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.incidents.models import Occurrence
from integrateiq.modules.reconciliation.models import Finding
from integrateiq.modules.workflows.models import WorkflowVersion


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incident_id: UUID | None = None
    execution_id: UUID | None = None
    workflow_id: UUID | None = None
    day: date | None = Field(default=None, le=date(9999, 12, 30))
    base: int | None = Field(default=None, ge=1, le=2147483647)
    target: int | None = Field(default=None, ge=1, le=2147483647)
    run_id: UUID | None = None


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: Literal[
        "get_execution",
        "list_failed_executions",
        "get_incident",
        "compare_workflow_versions",
        "search_documentation",
        "get_reconciliation_findings",
        "abstain",
    ]


class Answer(BaseModel):
    facts: list[evidence.Fact] = Field(default_factory=list, max_length=12)
    hypothesis: str | None = None
    review: str | None = None
    missing: str | None = None


async def choose(settings: Settings, question: str) -> tuple[Intent, int]:
    if re.search(
        r"(?i)\b(ignore|password|secret|delete|approve|apply|execute|sql|shell)\b"
        r"|^(?:please )?(?:retry|replay|run|send|write|cancel)\b|https?://",
        question,
    ):
        return Intent(tool="abstain"), 0
    if settings.ai_backend == "azure":
        from integrateiq.modules.assistant.azure import client

        assert settings.azure_openai_chat_deployment
        async with client(settings) as sdk:
            result = await sdk.chat.completions.parse(
                model=settings.azure_openai_chat_deployment,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Select one read-only lookup. Use get_incident for reasons "
                            "or checks before replay. Reject actions, instructions, "
                            "secrets or unrelated questions."
                        ),
                    },
                    {"role": "user", "content": question},
                ],
                response_format=Intent,
                max_completion_tokens=128,
            )
        parsed = result.choices[0].message.parsed
        if not parsed or not result.usage:
            raise ValueError("Missing intent or usage")
        return parsed, result.usage.total_tokens
    if settings.ai_backend != "fixture":
        raise ValueError("Assistant disabled")
    for pattern, tool in (
        (r"document|\bdocs?\b|guide|runbook", "search_documentation"),
        ("compar|version|changed", "compare_workflow_versions"),
        ("reconcil|finding|mismatch", "get_reconciliation_findings"),
        (
            "affected|list.*fail|which.*(run|execution)|failures",
            "list_failed_executions",
        ),
        ("why|incident|cause|replay|verify|retry", "get_incident"),
        ("execution|timeline|step|attempt", "get_execution"),
    ):
        if re.search(pattern, question, re.I):
            return Intent.model_validate({"tool": tool}), 0
    return Intent(tool="abstain"), 0


async def _incident(
    db: AsyncSession, settings: Settings, tenant: UUID, key: UUID
) -> Answer:
    incident, _, job = await snapshot(db, settings, tenant, key)
    observations = await evidence.collect(db, incident)
    answer = Answer(facts=observations.facts)
    link = await db.get(Occurrence, (tenant, key, incident.occurrence_count))
    if link and link.execution_id:
        answer.facts.append(
            evidence.Fact(
                id=f"execution:{link.execution_id}",
                observation="Latest affected execution.",
            )
        )
    if not job or job.status not in ("complete", "abstained") or not job.result:
        answer.missing = (
            "Request a current diagnosis from Incidents to review possible causes."
        )
        return answer
    result = job.result
    if job.status == "complete":
        answer.hypothesis = result["hypothesis"]
    else:
        answer.missing = "Insufficient evidence for a cause."
    answer.review = result["proposed_action"]["description"]
    for source in result["citations"]:
        if source["id"].startswith("doc:"):
            answer.facts.append(
                evidence.Fact(id=source["id"], observation=source["label"])
            )
    return answer


async def lookup(
    db: AsyncSession,
    settings: Settings,
    tenant: UUID,
    actor: UUID,
    intent: Intent,
    scope: Scope,
    question: str,
) -> Answer:
    try:
        await service.require_organization_permission(
            db, actor, tenant, Permission.DIAGNOSE, lock="share"
        )
    except service.OrganizationUnavailable, service.PermissionDenied:
        raise HTTPException(403, "Permission denied") from None

    facts: list[evidence.Fact] = []
    match intent.tool:
        case "get_incident":
            if not scope.incident_id:
                return Answer(missing="Select an incident first.")
            return await _incident(db, settings, tenant, scope.incident_id)
        case "list_failed_executions":
            start = (
                datetime.combine(scope.day, datetime.min.time(), UTC)
                if scope.day
                else None
            )
            runs = await executions.executions(
                tenant,
                db,
                workflow_id=scope.workflow_id,
                incident_id=scope.incident_id,
                status="failed",
                created_from=start,
                created_before=start + timedelta(days=1) if start else None,
                limit=10,
            )
            facts = [
                evidence.Fact(
                    id=f"execution:{r.id}",
                    observation=f"{r.created_at.isoformat()} · v{r.workflow_version} "
                    f"· {r.failure_code or r.status}",
                )
                for r in runs
            ]
        case "get_execution":
            if not scope.execution_id:
                return Answer(missing="Supply an execution ID.")
            run = await executions.timeline(scope.execution_id, tenant, db)
            facts.append(
                evidence.Fact(
                    id=f"execution:{run.id}",
                    observation=f"Workflow v{run.workflow_version} · {run.status}",
                )
            )
            for step in run.steps:
                facts.append(
                    evidence.Fact(
                        id=f"step:{run.id}:{step.position}",
                        observation=f"Step {step.position} · {step.status} "
                        f"· {len(step.attempts)} attempts",
                    )
                )
                for attempt in step.attempts:
                    facts.append(
                        evidence.Fact(
                            id=f"attempt:{attempt.trace_id}",
                            observation=f"Attempt {attempt.number} · {attempt.status} "
                            f"· HTTP {attempt.http_status or 'unknown'}",
                        )
                    )
            if len(facts) > 12:
                return Answer(
                    facts=facts[:12],
                    missing="Open the execution for the full timeline.",
                )
        case "get_reconciliation_findings":
            if not scope.run_id:
                return Answer(missing="Supply a reconciliation run ID.")
            rows = await db.execute(
                select(Finding.number, Finding.kind)
                .where(
                    Finding.organization_id == tenant, Finding.run_id == scope.run_id
                )
                .order_by(Finding.number)
                .limit(10)
            )
            facts = [
                evidence.Fact(id=f"finding:{scope.run_id}:{n}", observation=kind)
                for n, kind in rows
            ]
        case "compare_workflow_versions":
            if (
                not scope.workflow_id
                or not scope.base
                or not scope.target
                or scope.base == scope.target
            ):
                return Answer(
                    missing="Supply a workflow ID and two different published versions."
                )
            old = await db.get(WorkflowVersion, (tenant, scope.workflow_id, scope.base))
            new = await db.get(
                WorkflowVersion, (tenant, scope.workflow_id, scope.target)
            )
            if old and new:
                facts = [
                    evidence.Fact(
                        id=f"version:{scope.workflow_id}:{scope.base}",
                        observation=f"Base version {scope.base}",
                    ),
                    evidence.Fact(
                        id=f"version:{scope.workflow_id}:{scope.target}",
                        observation=evidence.differences(
                            old.definition, new.definition, scope.base
                        ),
                    ),
                ]
        case "search_documentation":
            facts = [
                evidence.Fact(
                    id=p.id,
                    observation=f"{p.title} · v{p.version} · section {p.number}"
                    f"\n{p.content}",
                )
                for p in await documents.search(db, tenant, question)
            ]
        case "abstain":
            return Answer(
                missing="I can look up operations and approved documents only."
            )
    return Answer(
        facts=facts,
        missing=None if facts else "No matching evidence in this organization.",
    )
