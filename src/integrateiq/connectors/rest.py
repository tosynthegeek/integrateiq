"""Bounded REST reads against approved origins and registered GET paths."""

import asyncio
import re
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from ipaddress import ip_address
from secrets import token_hex
from typing import Literal, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from integrateiq.core.config import RestCredential, Settings

LOCAL_ORIGINS = {"http://127.0.0.1:18080", "http://payment-rest:8080"}
HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PUBLIC_ORIGIN = re.compile(rf"https://(?:{HOST_LABEL}\.)+[a-z]{{2,63}}")


class RestConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    protocol: Literal["rest"] = "rest"
    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(max_length=261)
    auth_type: Literal["none", "bearer", "api_key"] = "none"
    secret_ref: str | None = Field(
        default=None, pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$"
    )
    timeout_seconds: int = Field(default=5, ge=1, le=10, strict=True)

    @model_validator(mode="after")
    def check_auth(self) -> Self:
        if (self.auth_type == "none") != (self.secret_ref is None):
            raise ValueError("Authentication requires a matching secret reference")
        return self


class TargetDenied(Exception):
    pass


class ProbeResult(BaseModel):
    healthy: bool
    reason: Literal["ok", "timeout", "unreachable", "redirect", "upstream_error"]


def validate_target(
    config: RestConfig, organization_id: UUID, settings: Settings
) -> RestCredential | None:
    origin = config.base_url
    if origin not in settings.rest_allowed_origins:
        raise TargetDenied
    if origin in LOCAL_ORIGINS:
        if settings.app_env not in {"development", "test"} or config.secret_ref:
            raise TargetDenied
    elif not PUBLIC_ORIGIN.fullmatch(origin):
        raise TargetDenied
    if config.secret_ref:
        credential = settings.local_rest_credentials.get(organization_id, {}).get(
            config.secret_ref
        )
        if (
            not credential
            or credential.origin != origin
            or credential.auth_type != config.auth_type
        ):
            raise TargetDenied
        return credential
    return None


async def resolve(origin: httpx.URL) -> str:
    records = await asyncio.get_running_loop().getaddrinfo(
        origin.host, origin.port or 443, type=socket.SOCK_STREAM
    )
    addresses = [ip_address(str(record[4][0])) for record in records]
    if not addresses:
        raise TargetDenied
    for address in addresses:
        if origin.host == "payment-rest" and origin.scheme == "http":
            if (
                not address.is_private
                or address.is_loopback
                or address.is_link_local
                or address.is_unspecified
                or address.is_reserved
            ):
                raise TargetDenied
        elif origin.host == "127.0.0.1" and origin.scheme == "http":
            if str(address) != origin.host:
                raise TargetDenied
        elif not address.is_global or address.is_multicast or address.is_reserved:
            raise TargetDenied
    return str(addresses[0])


@asynccontextmanager
async def _get(
    config: RestConfig,
    organization_id: UUID,
    settings: Settings,
    path: str,
    trace_id: UUID | None = None,
) -> AsyncIterator[httpx.Response]:
    credential = validate_target(config, organization_id, settings)
    origin = httpx.URL(config.base_url)
    headers = {"Host": origin.netloc.decode("ascii")}
    if credential:
        token = credential.value.get_secret_value()
        if config.auth_type == "bearer":
            headers["Authorization"] = f"Bearer {token}"
        else:
            headers["X-API-Key"] = token

    headers["Accept-Encoding"] = "identity"
    if trace_id:
        headers["traceparent"] = f"00-{trace_id.hex}-{token_hex(8)}-01"
    async with asyncio.timeout(config.timeout_seconds):
        # Connect to the validated IP without a second DNS lookup. Keep the
        # approved hostname for both HTTP routing and TLS verification.
        address = await resolve(origin)
        target = origin.copy_with(host=address, path=path)
        async with (
            httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=config.timeout_seconds,
            ) as client,
            client.stream(
                "GET",
                target,
                headers=headers,
                extensions={"sni_hostname": origin.host},
            ) as response,
        ):
            yield response


async def health_check(
    config: RestConfig, organization_id: UUID, settings: Settings
) -> ProbeResult:
    try:
        async with _get(config, organization_id, settings, "/health") as response:
            if response.is_success:
                return ProbeResult(healthy=True, reason="ok")
            return ProbeResult(
                healthy=False,
                reason="redirect" if response.is_redirect else "upstream_error",
            )
    except TimeoutError, httpx.TimeoutException:
        return ProbeResult(healthy=False, reason="timeout")
    except OSError, httpx.HTTPError, httpx.InvalidURL:
        return ProbeResult(healthy=False, reason="unreachable")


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
    config: RestConfig,
    organization_id: UUID,
    settings: Settings,
    payment_id: str,
    trace_id: UUID,
) -> PaymentResponse:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", payment_id):
        raise TargetDenied
    status = None
    try:
        async with _get(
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
