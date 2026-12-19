"""Shared policy, DNS pinning and transport for approved HTTP operations."""

import asyncio
import re
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_address
from secrets import token_hex
from typing import Literal, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from integrateiq.connectors.base import ProbeResult as ProbeResult
from integrateiq.connectors.base import TargetDenied as TargetDenied
from integrateiq.core.config import RestCredential, Settings
from integrateiq.infrastructure import managed, telemetry

SOAP_SIMULATORS = {"http://127.0.0.1:18081", "http://erp-soap:8080"}
LOCAL_ORIGINS = {"http://127.0.0.1:18080", "http://payment-rest:8080"}
HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PUBLIC_ORIGIN = re.compile(rf"https://(?:{HOST_LABEL}\.)+[a-z]{{2,63}}")


class HttpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    protocol: Literal["rest", "soap"] = "rest"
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


def validate_target(
    config: HttpConfig, organization_id: UUID, settings: Settings
) -> RestCredential | None:
    origin = config.base_url
    allowed = (
        settings.soap_allowed_origins
        if config.protocol == "soap"
        else settings.rest_allowed_origins
    )
    if origin not in allowed:
        raise TargetDenied
    if origin in (SOAP_SIMULATORS if config.protocol == "soap" else LOCAL_ORIGINS):
        if settings.app_env not in {"development", "test"} or config.secret_ref:
            raise TargetDenied
    elif not PUBLIC_ORIGIN.fullmatch(origin):
        raise TargetDenied
    if config.secret_ref:
        if settings.azure:
            binding = settings.azure.credentials.get(organization_id, {}).get(
                config.secret_ref
            )
            if (
                not binding
                or binding.origin != origin
                or binding.auth_type != config.auth_type
            ):
                raise TargetDenied
            return None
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
        if origin.host in {"payment-rest", "erp-soap"} and origin.scheme == "http":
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
async def request(
    config: HttpConfig,
    organization_id: UUID,
    settings: Settings,
    path: str,
    trace_id: UUID | None = None,
    *,
    body: bytes | None = None,
    action: str | None = None,
    operation_key: UUID | None = None,
    params: dict[str, str] | None = None,
) -> AsyncIterator[httpx.Response]:
    credential = validate_target(config, organization_id, settings)
    if settings.azure and config.secret_ref:
        ref = f"{config.auth_type}:{config.base_url}:{config.secret_ref}"
        value = await managed.secret(settings.azure, organization_id, "http", ref)
        try:
            credential = RestCredential.model_validate(
                {
                    "value": value,
                    "origin": config.base_url,
                    "auth_type": config.auth_type,
                }
            )
        except ValueError:
            raise TargetDenied from None
    origin = httpx.URL(config.base_url)
    headers = {"Host": origin.netloc.decode("ascii")}
    if credential:
        token = credential.value.get_secret_value()
        if config.auth_type == "bearer":
            headers["Authorization"] = f"Bearer {token}"
        else:
            headers["X-API-Key"] = token

    method = "GET"
    if path.startswith("/customers/"):
        if config.protocol != "rest" or config.base_url not in LOCAL_ORIGINS:
            raise TargetDenied
        headers["X-Organization-ID"] = str(organization_id)
    if body is not None and config.protocol == "rest":
        if (
            not operation_key
            or action
            or params
            or not re.fullmatch(
                r"/customers/[A-Za-z0-9_-]{1,64}/[A-Za-z0-9_-]{1,64}/[0-9]{1,12}", path
            )
        ):
            raise TargetDenied
        method = "PUT"
        headers.update(
            {"Content-Type": "application/json", "Idempotency-Key": str(operation_key)}
        )
    elif body is not None:
        method = "POST"
        if config.protocol != "soap" or not action or path != "/orders":
            raise TargetDenied
        headers.update(
            {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{action}"'}
        )
        if operation_key:
            headers["Idempotency-Key"] = str(operation_key)
        if config.base_url in SOAP_SIMULATORS:
            headers["X-Organization-ID"] = str(organization_id)
    headers["Accept-Encoding"] = "identity"
    with telemetry.span("connector." + config.protocol) as span:
        if trace_id:
            span.set_attribute("attempt.id", str(trace_id))
        if parent := telemetry.parent():
            headers["traceparent"] = parent
        elif trace_id:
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
                    method,
                    target,
                    params=params,
                    content=body,
                    headers=headers,
                    extensions={"sni_hostname": origin.host},
                ) as response,
            ):
                yield response


async def health_check(
    config: HttpConfig, organization_id: UUID, settings: Settings
) -> ProbeResult:
    try:
        async with request(config, organization_id, settings, "/health") as response:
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
