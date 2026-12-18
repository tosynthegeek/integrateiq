"""Exclude workflow names, mappings, business identifiers and payloads."""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.assistant.documents import Passage
from integrateiq.modules.executions.models import Execution, StepAttempt
from integrateiq.modules.incidents.models import Incident, Occurrence
from integrateiq.modules.workflows.models import WorkflowVersion


class Fact(BaseModel):
    id: str
    observation: str


@dataclass(frozen=True)
class Evidence:
    code: str
    category: str
    http_status: int | None
    version: int
    facts: list[Fact]
    documents: list[Passage]

    @property
    def query(self) -> str:
        return self.code.replace("_", " ") + " " + str(self.http_status or "")

    def context(self) -> dict[str, object]:
        return {
            "facts": [fact.model_dump() for fact in self.facts],
            "references": [
                {"id": p.id, "untrusted_text": p.content} for p in self.documents
            ],
        }


async def collect(db: AsyncSession, incident: Incident) -> Evidence:
    tenant = incident.organization_id
    link = await db.get(Occurrence, (tenant, incident.id, incident.occurrence_count))
    if not link:
        raise ValueError("Missing incident occurrence")
    version = incident.workflow_version
    code = incident.code
    facts = [
        Fact(
            id=f"incident:{incident.id}:{incident.revision}",
            observation=(
                f"{incident.category} / {code}. "
                f"Connector {incident.connector or 'unknown'}. "
                f"Workflow v{version}. Occurrences {incident.occurrence_count}."
            ),
        )
    ]
    status = None
    if link.execution_id:
        attempt = (
            await db.execute(
                select(
                    StepAttempt.trace_id,
                    StepAttempt.http_status,
                    StepAttempt.number,
                    StepAttempt.kind,
                    StepAttempt.status,
                )
                .where(
                    StepAttempt.organization_id == tenant,
                    StepAttempt.execution_id == link.execution_id,
                    StepAttempt.step_id == incident.step_id,
                    StepAttempt.started_at <= link.seen_at,
                )
                .order_by(StepAttempt.number.desc())
                .limit(1)
            )
        ).first()
        if attempt:
            status = attempt.http_status
            facts.append(
                Fact(
                    id=f"attempt:{attempt.trace_id}",
                    observation=(
                        f"Attempt {attempt.number} ({attempt.kind}) {attempt.status}. "
                        f"HTTP status {status or 'unavailable'}."
                    ),
                )
            )
    else:
        facts.append(
            Fact(
                id=f"finding:{link.run_id}:{link.finding_number}",
                observation=f"Reconciliation reported {code}.",
            )
        )
    prior = (
        await db.execute(
            select(Execution.id, Execution.workflow_version)
            .where(
                Execution.organization_id == tenant,
                Execution.workflow_id == incident.workflow_id,
                Execution.status == "succeeded",
                Execution.finished_at < link.seen_at,
            )
            .order_by(Execution.created_at.desc())
            .limit(1)
        )
    ).first()
    if prior:
        facts.append(
            Fact(
                id=f"success:{prior.id}",
                observation=(
                    f"A previous execution succeeded on v{prior.workflow_version}."
                ),
            )
        )
    if version > 1:
        definitions = list(
            await db.scalars(
                select(WorkflowVersion.definition)
                .where(
                    WorkflowVersion.organization_id == tenant,
                    WorkflowVersion.workflow_id == incident.workflow_id,
                    WorkflowVersion.version.in_([version - 1, version]),
                )
                .order_by(WorkflowVersion.version)
            )
        )
        if len(definitions) == 2:
            facts.append(
                Fact(
                    id=f"version:{incident.workflow_id}:{version}",
                    observation=differences(
                        definitions[0], definitions[1], version - 1
                    ),
                )
            )
    related = await db.scalar(
        select(Incident.id)
        .where(
            Incident.organization_id == tenant,
            Incident.workflow_id == incident.workflow_id,
            Incident.id != incident.id,
            Incident.code == code,
            Incident.status == "resolved",
            Incident.last_seen_at < link.seen_at,
        )
        .order_by(Incident.last_seen_at.desc())
        .limit(1)
    )
    if related:
        facts.append(
            Fact(
                id=f"resolved:{related}",
                observation=("A similar incident was resolved. Cause unverified."),
            )
        )
    return Evidence(code, incident.category, status, version, facts, [])


def differences(old: dict[str, Any], new: dict[str, Any], base: int) -> str:
    before, after = ({s["id"]: s for s in d["steps"]} for d in (old, new))
    changes = sum(before.get(k) != after.get(k) for k in before.keys() | after.keys())
    mapped = sum(
        before[k]["mapping"] != after[k]["mapping"]
        for k in before.keys() & after.keys()
    )
    schemas = sum(
        (before[k].get("mapping") or {}).get("source_schema")
        != (after[k].get("mapping") or {}).get("source_schema")
        for k in before.keys() & after.keys()
    )
    config = sum(
        old.get(k) != new.get(k) for k in (old.keys() | new.keys()) - {"steps"}
    )
    return (
        f"Compared with v{base} · steps changed {changes} · mappings changed {mapped} "
        f"· source schemas changed {schemas} · other settings changed {config}."
    )
