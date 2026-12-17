"""Bounded REST reads for the registered payment operation."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from uuid import UUID

import httpx

from integrateiq.connectors.http import HttpConfig, TargetDenied, request
from integrateiq.core.config import Settings


@dataclass(frozen=True)
class PaymentResponse:
    status: int | None
    body: bytes = b""
    error: str | None = None
    transient: bool = False
    retry_after: timedelta = timedelta(0)


def _retry_after(value: str | None) -> timedelta:
    if not value:
        return timedelta(0)
    if value.isascii() and value.isdigit():
        # A hint beyond the one-hour execution budget must stop retries.
        return timedelta(seconds=int(value) if len(value) <= 5 else 86400)
    try:
        return max(parsedate_to_datetime(value) - datetime.now(UTC), timedelta(0))
    except TypeError, ValueError, OverflowError:
        return timedelta(0)


async def get_payment(
    config: HttpConfig,
    organization_id: UUID,
    settings: Settings,
    payment_id: str,
    trace_id: UUID,
) -> PaymentResponse:
    if config.protocol != "rest" or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,128}", payment_id
    ):
        raise TargetDenied
    status = None
    try:
        async with request(
            config, organization_id, settings, f"/payments/{payment_id}", trace_id
        ) as response:
            status = response.status_code
            if status in {408, 429, 500, 502, 503, 504}:
                return PaymentResponse(
                    status,
                    error="rate_limited" if status == 429 else "temporary_http",
                    transient=True,
                    retry_after=_retry_after(response.headers.get("Retry-After")),
                )
            if status != 200:
                return PaymentResponse(status, error="unexpected_http_status")
            if (
                response.headers.get("content-encoding", "identity").lower()
                != "identity"
            ):
                return PaymentResponse(status, error="invalid_response")
            body = bytearray()
            async for part in response.aiter_bytes():
                if len(body) + len(part) > 16384:
                    return PaymentResponse(status, error="response_too_large")
                body.extend(part)
            return PaymentResponse(status, bytes(body))
    except TimeoutError, httpx.TimeoutException:
        return PaymentResponse(status, error="timeout", transient=True)
    except OSError, httpx.NetworkError, httpx.RemoteProtocolError:
        return PaymentResponse(status, error="unreachable", transient=True)
    except httpx.HTTPError, httpx.InvalidURL:
        return PaymentResponse(status, error="invalid_response")
