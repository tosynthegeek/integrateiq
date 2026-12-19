from unittest.mock import patch
from uuid import uuid4

import pytest
from entra_helpers import Directory
from httpx import ASGITransport, AsyncClient, Request, Response
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from workflow_helpers import headers

from integrateiq.core.config import Settings
from integrateiq.main import create_app
from integrateiq.modules.identity.entra import KeysUnavailable, Verifier
from integrateiq.modules.identity.seed import demo_id, seed

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_directory_claims_and_memberships(
    app_settings: Settings, session: AsyncSession
) -> None:
    with pytest.raises(ValidationError):
        Settings(auth_backend="entra", entra=None)
    directory = Directory(app_settings)
    await seed(session)
    await directory.provision(session)
    app = create_app(directory.settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://local"
        ) as client,
    ):
        with patch.object(app.state.entra, "_load", directory.load):
            profile = "/api/v1/me"
            for change in [
                {"aud": "other"},
                {"iss": "other"},
                {"exp": 1},
                {"tid": str(uuid4())},
                {"azp": "other"},
                {"scp": "wrong_access_as_user"},
                {"ver": "1.0"},
                {"sub": "alex"},
                {"nbf": 4102444800},
                {"exp": []},
            ]:
                token = directory.token(**change)
                assert (
                    await client.get(
                        profile, headers={"Authorization": "Bearer " + token}
                    )
                ).status_code == 401
            other = Directory(app_settings)
            other.config = directory.config
            for invalid in (other.token(), "test-secret-alex", "not-a-jwt"):
                assert (
                    await client.get(
                        profile, headers={"Authorization": "Bearer " + invalid}
                    )
                ).status_code == 401
            client.headers["Authorization"] = "Bearer " + directory.token()
            result = await client.get(profile)
            assert result.status_code == 200
            assert len(result.json()["memberships"]) == 2
            for org, status in (
                (demo_id("north"), 200),
                (demo_id("south"), 403),
                (uuid4(), 404),
            ):
                result = await client.get(
                    "/api/v1/members", headers={"X-Organization-ID": str(org)}
                )
                assert result.status_code == status
            assert directory.calls == 1


async def test_audit_cursor_and_redaction(client: AsyncClient) -> None:
    client.headers.update(headers())
    root = "/api/v1/audit"
    for name in ("Sensitive company", "New name"):
        result = await client.patch(
            "/api/v1/organizations/" + str(demo_id("north")), json={"name": name}
        )
        assert result.status_code == 200
    first = await client.get(root + "?limit=1")
    assert "New name" not in first.text and "Sensitive company" not in first.text
    (item,) = first.json()
    assert item["action"] == "organization.renamed"
    page = root + "?after=" + item["id"]
    assert (await client.get(page)).json()[0]["id"] != item["id"]
    assert (await client.get(page, headers=headers("tay", "south"))).status_code == 404
    assert (await client.get(root, headers=headers("sam"))).status_code == 403


async def test_directory_key_source_rotation_and_expiry(app_settings: Settings) -> None:
    directory = Directory(app_settings)
    verifier = Verifier(directory.config)
    url = (
        "https://login.microsoftonline.com/"
        f"{directory.config.tenant_id}/discovery/v2.0/keys"
    )
    key = {**directory.jwk, "kid": "test", "use": "sig"}
    with patch.object(AsyncClient, "get") as fetch:
        fetch.return_value = Response(
            200, request=Request("GET", url), json={"keys": [key]}
        )
        assert await verifier.subject(directory.token()) == "external-alex"
        fetch.assert_awaited_once_with(url)
        rotated = Directory(app_settings)
        rotated.config = directory.config
        token = rotated.token()
        assert await verifier.subject(token) is None
        assert fetch.await_count == 1
        verifier.expires = verifier.refresh_after = 0
        fetch.return_value = Response(503, request=Request("GET", url))
        with pytest.raises(KeysUnavailable):
            await verifier.subject(directory.token())
        verifier.refresh_after = 0
        fetch.return_value = Response(
            200,
            request=Request("GET", url),
            json={"keys": [{**rotated.jwk, "kid": "test", "use": "sig"}]},
        )
        assert await verifier.subject(token) == "external-alex"
        assert await verifier.subject(directory.token()) is None


async def test_timer_requires_exact_application_identity(
    app_settings: Settings,
) -> None:
    from integrateiq.core.config import AzureConfig

    directory = Directory(app_settings)
    client_id, principal = uuid4(), uuid4()
    app = create_app(directory.settings)
    directory.settings.azure = AzureConfig(
        client_id=uuid4(),
        storage_account="testabc",
        vault="demo-vault",
        timer_client_id=client_id,
        timer_principal_id=principal,
    )
    path = "/internal/v1/tick"
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://local"
        ) as client,
    ):
        with (
            patch.object(app.state.entra, "_load", directory.load),
            patch(
                "integrateiq.modules.triggers.timer.tick", return_value=(1, 2)
            ) as tick,
        ):
            assert (await client.post(path)).status_code == 401
            claims = {"azp": str(client_id), "oid": str(principal), "scp": None}
            for change in (
                {"azp": "wrong"},
                {"oid": "wrong"},
                {"aud": "wrong"},
                {"scp": "access_as_user"},
                {"exp": 1},
            ):
                bad = directory.token(**{**claims, **change})
                assert (
                    await client.post(path, headers={"Authorization": "Bearer " + bad})
                ).status_code == 403
            tick.assert_not_called()
            client.headers["Authorization"] = "Bearer " + directory.token(**claims)
            assert (await client.get("/api/v1/me")).status_code == 401
            assert (await client.post(path)).json() == {
                "workflows": 1,
                "reconciliation": 2,
            }
            tick.assert_awaited_once()
