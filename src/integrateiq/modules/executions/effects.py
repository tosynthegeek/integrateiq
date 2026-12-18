"""Durable business identity shared across executions, retries and verification."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.executions.models import BusinessEffect, Execution, StepAttempt


@dataclass(frozen=True)
class Intent:
    destination_id: UUID
    operation: str
    business_key: str
    # Canonical business content, excluding authentication and transport fields.
    content: bytes

    def __post_init__(self) -> None:
        if (
            not self.operation.strip()
            or not self.business_key.strip()
            or not self.content
        ):
            raise ValueError("Missing write identity or content")


class EffectConflict(Exception):
    """The same business key was used for a different request."""


async def reserve(
    session: AsyncSession, run: Execution, step_id: str, intent: Intent
) -> tuple[BusinessEffect, str]:
    """Caller holds the execution lock. Only the reservation winner can send."""
    scope = {
        "organization_id": run.organization_id,
        "destination_id": intent.destination_id,
        "operation": intent.operation,
        "business_key_hash": sha256(intent.business_key.encode()).digest(),
    }
    digest = sha256(intent.content).digest()
    previous = await session.scalar(
        select(StepAttempt.operation_key).where(
            StepAttempt.organization_id == run.organization_id,
            StepAttempt.execution_id == run.id,
            StepAttempt.step_id == step_id,
            StepAttempt.number == 1,
        )
    )
    if run.verification_key and previous != run.verification_key:
        raise EffectConflict
    if previous is None:
        inserted = await session.scalar(
            insert(BusinessEffect)
            .values(**scope, request_hash=digest, status="unresolved")
            .on_conflict_do_nothing(constraint="uq_business_effect")
            .returning(BusinessEffect)
        )
        if inserted is not None:
            return inserted, "write"

    effect = await session.scalar(
        select(BusinessEffect).filter_by(**scope).with_for_update()
    )
    if effect is None or effect.request_hash != digest:
        raise EffectConflict
    if previous is not None and previous != effect.operation_key:
        raise EffectConflict
    if effect.status == "confirmed":
        return effect, "reuse"
    if effect.status == "rejected":
        return effect, "rejected"
    if effect.status == "retryable" and run.verification_key is None:
        # A new event must not bypass the original step's delay or retry budget.
        if previous is None:
            return effect, "retry_pending"
        effect.status = "unresolved"
        return effect, "write"
    return effect, "verify"


async def settle(
    session: AsyncSession,
    run: Execution,
    attempt: StepAttempt,
    reference: str | None,
) -> None:
    """Save proof in the same transaction as the fenced step and continuation."""
    if run.verification_key is None or run.verification_key != attempt.operation_key:
        raise ValueError("Write intent does not match the execution")
    effect = await session.get(
        BusinessEffect,
        (run.organization_id, run.verification_key),
        with_for_update=True,
    )
    if effect is None:
        raise ValueError("Missing reservation")
    if attempt.status == "succeeded":
        if not reference or (
            effect.external_reference and effect.external_reference != reference
        ):
            raise ValueError("Missing or conflicting destination proof")
        effect.status = "confirmed"
        effect.external_reference = reference
        run.verification_key = None
    elif attempt.status == "failed":
        if (
            attempt.kind != "write"
            or effect.status != "unresolved"
            or attempt.error_code
            not in (
                "write_not_sent",
                "write_rejected",
                "write_access_denied",
                "soap_contract_mismatch",
            )
        ):
            raise ValueError("Cannot release an uncertain or confirmed effect")
        # Only an explicitly unsent request can be attempted again.
        if run.status == "retry_wait" and attempt.error_code != "write_not_sent":
            raise ValueError("Retry requires proof of non-delivery")
        # A denied preflight leaves the reservation with this execution. Only
        # an approved resume can dispatch it. Cancellation still closes it.
        paused = run.status == "failed" and attempt.error_code == "write_access_denied"
        effect.status = (
            "retryable" if run.status == "retry_wait" or paused else "rejected"
        )
        run.verification_key = None
