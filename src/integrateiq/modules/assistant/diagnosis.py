"""Constrain model output to cited, advisory classifications and review steps."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from integrateiq.modules.assistant.evidence import Evidence

PROMPT_VERSION = "diagnosis-1"
type Category = Literal[
    "schema_mismatch",
    "rate_limit",
    "authorization",
    "availability",
    "mapping",
    "missing_record",
    "discrepancy",
    "uncertain_effect",
    "insufficient_evidence",
]

GUIDANCE: dict[Category, tuple[str, str]] = {
    "schema_mismatch": (
        "The partner contract may differ from the published mapping.",
        "Compare the approved schema with the mapped fields and dry-run any change.",
    ),
    "rate_limit": (
        "The partner may be throttling requests.",
        "Check the partner quota and retry timing before requesting recovery.",
    ),
    "authorization": (
        "The destination may have denied access.",
        "Review connection permissions and the credential reference with an admin.",
    ),
    "availability": (
        "A service or connection may be unavailable.",
        "Check connection status and recent partner health before retrying.",
    ),
    "mapping": (
        "An input or conversion may violate the mapping contract.",
        "Review field types and required values with a synthetic dry run.",
    ),
    "missing_record": (
        "The expected record may be absent or delayed.",
        "Verify the source and destination and check the reconciliation grace period.",
    ),
    "discrepancy": (
        "The compared records may differ.",
        "Inspect the finding and rerun reconciliation before proposing a repair.",
    ),
    "uncertain_effect": (
        "The destination may already have processed a write.",
        "Verify the original business effect at the destination. Do not resend.",
    ),
    "insufficient_evidence": (
        "No supported cause identified.",
        "Request additional sanitized attempt evidence or approved documentation.",
    ),
}


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Category
    confidence: Literal["low", "medium", "high"]
    evidence_ids: list[str] = Field(min_length=1, max_length=8)


def classify(e: Evidence) -> Category:
    if e.category == "outcome_unknown":
        return "uncertain_effect"
    if e.code == "soap_contract_mismatch":
        return "schema_mismatch"
    if e.code == "rate_limited" or e.http_status == 429:
        return "rate_limit"
    if e.http_status in (401, 403) or e.code == "write_access_denied":
        return "authorization"
    if e.code in {
        "required",
        "source",
        "target",
        "conversion",
        "expected_scalar",
        "expected_records",
        "invalid_order",
    }:
        return "mapping"
    if e.code.endswith("_not_found") or e.code in ("missing", "late"):
        return "missing_record"
    if e.category == "reconciliation" and e.code in ("mismatch", "duplicate"):
        return "discrepancy"
    if (
        (e.http_status and 500 <= e.http_status < 600)
        or e.code.endswith(("unavailable", "unreachable"))
        or e.code in ("timeout", "temporary_http")
    ):
        return "availability"
    return "insufficient_evidence"


def fixture(e: Evidence) -> Assessment:
    category = classify(e)
    return Assessment(
        category=category,
        confidence="low" if category == "insufficient_evidence" else "medium",
        evidence_ids=[fact.id for fact in e.facts] + [p.id for p in e.documents[:2]],
    )


def validate(e: Evidence, answer: Assessment) -> dict[str, object]:
    sources = {f.id: f.observation for f in e.facts}
    sources.update(
        {p.id: f"{p.title} · v{p.version} · section {p.number}" for p in e.documents}
    )
    ids = answer.evidence_ids
    if (
        len(set(ids)) != len(ids)
        or e.facts[0].id not in ids
        or not set(ids) <= sources.keys()
    ):
        raise ValueError("Unsupported citation")
    category = answer.category
    if category != classify(e):
        category = "insufficient_evidence"
    if (
        e.http_status
        and category in ("authorization", "rate_limit", "availability")
        and not any(key.startswith("attempt:") for key in ids)
    ):
        category = "insufficient_evidence"
    abstain = category == "insufficient_evidence"
    hypothesis, action = GUIDANCE[category]
    return {
        "summary": e.facts[0].observation,
        "category": category,
        "hypothesis": hypothesis,
        "confidence": "low" if abstain else answer.confidence,
        "missing_evidence": ["Verified cause or additional partner evidence"]
        if abstain
        else [],
        "citations": [{"id": key, "label": sources[key]} for key in ids],
        "proposed_action": {
            "type": "review",
            "base_workflow_version": e.version,
            "description": action,
        },
        "requires_approval": True,
    }
