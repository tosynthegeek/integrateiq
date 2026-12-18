"""Run one write or one verification through the execution consumer."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.modules.executions import effects, progress, service
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.progress import StepResult
from integrateiq.modules.executions.service import Claim, Outcome, Result


@dataclass(frozen=True)
class Receipt:
    """Evidence normalized from the destination, independent of the request."""

    business_key: str
    content: bytes
    external_reference: str


class NotSent(Exception):
    """The connector can prove that no request was transmitted."""


class AccessDenied(Exception):
    """The write was never issued and access must be restored before resume."""


class Rejected(Exception):
    """The destination definitively refused the operation without applying it."""

    code = "write_rejected"


class Destination(Protocol):
    @property
    def http_status(self) -> int | None: ...

    async def send(
        self, intent: Intent, operation_key: UUID, trace_id: UUID
    ) -> Receipt | None: ...

    async def lookup(
        self, business_key: str, operation_key: UUID, trace_id: UUID
    ) -> Receipt | None: ...


type Bind = Callable[[AsyncSession], Awaitable[tuple[Intent, Destination]]]


class _Exhausted(Exception):
    """Roll back a new reservation if no write attempt is available."""


async def execute(
    sessions: async_sessionmaker[AsyncSession],
    claim: Claim,
    step: StepResult,
    bind: Bind,
    *,
    final: bool = True,
) -> Result:
    try:
        async with sessions.begin() as session:
            intent, destination = await bind(session)
            run, now = await service.owned(session, claim)
            policy = await service.retry_policy(session, run)
            effect, kind = await effects.reserve(session, run, step.step_id, intent)
            if kind == "retry_pending":
                return Result(
                    Outcome.FAILED, error_code="effect_retry_pending", step=step
                )
            if kind == "rejected":
                return Result(Outcome.FAILED, error_code="write_rejected", step=step)
            key, reference = effect.operation_key, effect.external_reference
            attempt = await progress.begin(
                session,
                run,
                step,
                now,
                policy.max_attempts,
                kind=kind,
                operation_key=key,
            )
            if attempt is None:
                raise _Exhausted
    except effects.EffectConflict:
        return Result(Outcome.FAILED, error_code="effect_conflict", step=step)
    except _Exhausted:
        return Result(Outcome.FAILED, error_code="retries_exhausted", step=step)

    number, trace_id = attempt
    step = replace(step, number=number)
    if kind != "reuse":
        receipt = None
        try:
            async with asyncio.timeout(min(10, (claim.deadline - now).total_seconds())):
                if kind == "write":
                    receipt = await destination.send(intent, key, trace_id)
                else:
                    receipt = await destination.lookup(
                        intent.business_key, key, trace_id
                    )
        except NotSent:
            step = replace(step, http_status=destination.http_status)
            if kind == "write":
                return Result(
                    Outcome.RETRY_SAFE, error_code="write_not_sent", step=step
                )
        except AccessDenied:
            if kind == "write":
                code = (
                    "write_access_denied"
                    if number < policy.max_attempts
                    else "write_rejected"
                )
                return Result(Outcome.FAILED, error_code=code, step=step)
        except Rejected as rejection:
            step = replace(step, http_status=destination.http_status)
            if kind == "write":
                return Result(Outcome.FAILED, error_code=rejection.code, step=step)
        except OSError:
            # Includes timeout and connection loss. Neither proves non-delivery.
            pass

        step = replace(step, http_status=destination.http_status)
        if (
            receipt is None
            or receipt.business_key != intent.business_key
            or receipt.content != intent.content
            or not receipt.external_reference.strip()
        ):
            if kind == "write":
                return Result(Outcome.VERIFY, error_code="write_unconfirmed", step=step)
            error = "verification_mismatch" if receipt else "verification_inconclusive"
            return Result(Outcome.UNKNOWN, error_code=error, step=step)
        reference = receipt.external_reference

    return Result(
        Outcome.SUCCEEDED if final else Outcome.CONTINUE,
        step=replace(
            step, external_reference=reference, output={"external_reference": reference}
        ),
    )
