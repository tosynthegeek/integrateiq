import asyncio
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from integrateiq.connectors import rest
from integrateiq.core.config import RestCredential, Settings

ORG = uuid4()
ORIGIN = "https://partner.example"


def settings(origin: str = ORIGIN) -> Settings:
    return Settings(
        app_env="test", rest_allowed_origins=[origin], local_rest_credentials={}
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://partner.example",
        "https://169.254.169.254",
        "https://partner.example:8000",
        "https://partner.example/path",
        "https://name@partner.example",
        "https://partner.example?query",
        "https://partner.example#fragment",
    ],
)
def test_invalid_origins_are_denied_even_if_listed(url: str) -> None:
    with pytest.raises(rest.TargetDenied):
        rest.validate_target(
            rest.RestConfig(name="Example", base_url=url), ORG, settings(url)
        )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "10.0.0.1",
        "169.254.169.254",
        "::ffff:127.0.0.1",
        "224.0.0.1",
    ],
)
@pytest.mark.asyncio
async def test_nonpublic_or_mixed_dns_denied(address: str) -> None:
    records = [(0, 0, 0, "", (ip, 443)) for ip in ("8.8.8.8", address)]
    with (
        patch.object(
            asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=records)
        ),
        pytest.raises(rest.TargetDenied),
    ):
        await rest.resolve(httpx.URL(ORIGIN))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "reason"), [(200, "ok"), (307, "redirect"), (503, "upstream_error")]
)
@pytest.mark.parametrize("auth_type", ["bearer", "api_key"])
async def test_pinned_health_request(status: int, reason: str, auth_type: str) -> None:
    credential = RestCredential.model_validate(
        {"origin": ORIGIN, "auth_type": auth_type, "value": "example-secret"}
    )
    config = rest.RestConfig(
        name="Payments",
        base_url=ORIGIN,
        auth_type=credential.auth_type,
        secret_ref="approved",
    )
    policy = settings()
    policy.local_rest_credentials = {ORG: {"approved": credential}}
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "GET" and str(request.url) == "https://8.8.8.8/health"
        assert request.headers["host"] == "partner.example"
        assert request.extensions["sni_hostname"] == "partner.example"
        if auth_type == "bearer":
            assert request.headers["Authorization"] == "Bearer example-secret"
        else:
            assert request.headers["X-API-Key"] == "example-secret"
        return httpx.Response(
            status, headers={"Location": "http://127.0.0.1"}, content=b"private data"
        )

    transport = httpx.MockTransport(handle)
    with (
        patch.object(rest, "resolve", AsyncMock(return_value="8.8.8.8")),
        patch.object(
            httpx.AsyncHTTPTransport,
            "handle_async_request",
            transport.handle_async_request,
        ),
    ):
        result = await rest.health_check(config, ORG, policy)
    assert len(calls) == 1
    assert result.healthy == (status == 200)
    assert result.reason == reason
    assert "private" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_deadline_includes_dns() -> None:
    config = rest.RestConfig(name="Demo", base_url=ORIGIN, timeout_seconds=1)

    async def stalled(_: httpx.URL) -> str:
        await asyncio.sleep(3)
        raise AssertionError("Deadline did not cancel lookup")

    with patch.object(rest, "resolve", stalled):
        assert (await rest.health_check(config, ORG, settings())).reason == "timeout"


def test_simulator_is_local_only() -> None:
    with pytest.raises(ValidationError, match="Local REST"):
        Settings(
            app_env="production",
            rest_allowed_origins=["http://payment-rest:8080"],
            database_url=SecretStr("postgresql+asyncpg://server/database"),
            auth_backend="disabled",
            local_auth_tokens={},
            app_debug=False,
        )


@pytest.mark.asyncio
async def test_policy_is_rechecked_before_dns() -> None:
    policy = settings()
    config = rest.RestConfig(name="Partner", base_url=ORIGIN)
    rest.validate_target(config, ORG, policy)
    policy.rest_allowed_origins.clear()
    with patch.object(rest, "resolve") as lookup, pytest.raises(rest.TargetDenied):
        await rest.health_check(config, ORG, policy)
    lookup.assert_not_called()


@pytest.mark.asyncio
async def test_unreachable_does_not_leak_internal_details() -> None:
    config = rest.RestConfig(name="Partner", base_url=ORIGIN)
    with patch.object(rest, "resolve", side_effect=OSError("private failure details")):
        result = await rest.health_check(config, ORG, settings())
    assert result.model_dump() == {"healthy": False, "reason": "unreachable"}
