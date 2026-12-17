import asyncio
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.connectors.rest import ProbeResult
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.connections.models import ConnectionVersion
from integrateiq.modules.identity.seed import demo_id

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
PATH = "/api/v1/connections"
PAYMENT = {"name": "Payment", "base_url": "http://127.0.0.1:18080"}


def headers(user: str = "alex", tenant: str = "north") -> dict[str, str]:
    return {
        "Authorization": f"Bearer test-secret-{user}",
        "X-Organization-ID": str(demo_id(tenant)),
    }


async def register(client: AsyncClient) -> str:
    result = await client.post(PATH, headers=headers(), json=PAYMENT)
    assert result.status_code == 201
    assert result.json()["revision"] == 1
    return f"{PATH}/{result.json()['id']}"


async def test_tenant_admin_required(client: AsyncClient) -> None:
    url = await register(client)
    assert (await client.get(PATH)).status_code == 401
    for user, tenant, expected in [
        ("sam", "north", 403),
        ("alex", "south", 403),
        ("tay", "north", 404),
    ]:
        result = await client.post(PATH, headers=headers(user, tenant), json=PAYMENT)
        assert result.status_code == expected
    other = headers("tay", "south")
    assert (await client.get(PATH, headers=other)).json() == []
    assert (await client.get(url, headers=other)).status_code == 404
    assert (
        await client.patch(
            url, headers=other, json={"expected_revision": 1, "enabled": False}
        )
    ).status_code == 404
    assert (await client.post(url + "/test", headers=other)).status_code == 404


async def test_revision_history_and_disable(
    client: AsyncClient, session: AsyncSession
) -> None:
    url = await register(client)
    revision = await client.patch(
        url, headers=headers(), json={"expected_revision": 1, "timeout_seconds": 2}
    )
    assert revision.json()["revision"] == 2
    original = await client.get(url + "?revision=1", headers=headers())
    assert original.json()["timeout_seconds"] == 5
    assert (await client.get(url, headers=headers())).json()["timeout_seconds"] == 2
    assert (await client.get(url + "?revision=3", headers=headers())).status_code == 404
    with patch(
        "integrateiq.connectors.rest.health_check", new_callable=AsyncMock
    ) as check:
        check.return_value = ProbeResult(healthy=True, reason="ok")
        assert (await client.post(url + "/test?revision=1", headers=headers())).json()[
            "healthy"
        ]
        assert check.await_args is not None
        assert check.await_args.args[0].timeout_seconds == 5
        disabled = await client.patch(
            url, headers=headers(), json={"expected_revision": 2, "enabled": False}
        )
        assert disabled.json()["enabled"] is False
        for suffix in ("", "?revision=1"):
            assert (
                await client.post(url + "/test" + suffix, headers=headers())
            ).status_code == 409
        assert check.await_count == 1
    current = await client.get(url + "?revision=1", headers=headers())
    assert current.json()["enabled"] is False
    events = (
        await session.scalars(
            select(AuditEvent)
            .where(AuditEvent.entity_id == UUID(revision.json()["id"]))
            .order_by(AuditEvent.created_at)
        )
    ).all()
    assert len(events) == 3
    assert events[-1].changed_fields == ["enabled"]


async def test_concurrent_edits_and_pagination(client: AsyncClient) -> None:
    url = await register(client)
    results = await asyncio.gather(
        *[
            client.patch(
                url, headers=headers(), json={"expected_revision": 1, "name": name}
            )
            for name in ("New", "Other")
        ]
    )
    assert sorted(response.status_code for response in results) == [200, 409]
    assert (await client.get(url, headers=headers())).json()["revision"] == 2
    await register(client)
    first = (await client.get(PATH + "?limit=1", headers=headers())).json()
    assert len(first) == 1
    after = (
        await client.get(PATH + "?after=" + first[0]["id"], headers=headers())
    ).json()
    assert after and all(row["id"] > first[0]["id"] for row in after)


async def test_invalid_configuration_is_not_saved(client: AsyncClient) -> None:
    for change in [
        {"timeout_seconds": 0},
        {"timeout_seconds": 11},
        {"base_url": "https://other.example"},
        {"secret_ref": "payments"},
        {"token": "sensitive"},
    ]:
        result = await client.post(PATH, headers=headers(), json=PAYMENT | change)
        assert result.status_code == 422
        assert "sensitive" not in result.text
    url = await register(client)
    result = await client.patch(
        url,
        headers=headers(),
        json={"expected_revision": 1, "base_url": "https://other.example"},
    )
    assert result.status_code == 422
    assert (await client.get(url, headers=headers())).json()["revision"] == 1


async def test_secret_reference_is_tenant_scoped(
    client: AsyncClient, session: AsyncSession
) -> None:
    config = {
        "name": "Remote",
        "base_url": "https://partner.example",
        "auth_type": "bearer",
        "secret_ref": "payments",
    }
    result = await client.post(PATH, headers=headers(), json=config)
    assert result.status_code == 201
    assert "private-bearer" not in result.text
    persisted = await session.get(
        ConnectionVersion, (demo_id("north"), UUID(result.json()["id"]), 1)
    )
    assert persisted is not None and persisted.config["secret_ref"] == "payments"
    assert "private-bearer" not in str(persisted.config)
    other = await client.post(PATH, headers=headers("tay", "south"), json=config)
    assert other.status_code == 422


async def test_revisions_are_immutable(session: AsyncSession) -> None:
    with pytest.raises(DBAPIError, match="immutable"):
        await session.execute(text("DELETE FROM connection_versions WHERE false"))


async def test_one_active_probe_and_no_lock_during_io(client: AsyncClient) -> None:
    url = await register(client)
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_probe(*args: object) -> ProbeResult:
        started.set()
        await finish.wait()
        return ProbeResult(healthy=True, reason="ok")

    with patch("integrateiq.connectors.rest.health_check", slow_probe):
        async with asyncio.timeout(5):
            first = asyncio.create_task(client.post(url + "/test", headers=headers()))
            try:
                await started.wait()
                duplicate = await client.post(url + "/test", headers=headers())
                assert duplicate.status_code == 409
                disabled = await client.patch(
                    url,
                    headers=headers(),
                    json={"expected_revision": 1, "enabled": False},
                )
                assert disabled.status_code == 200
            finally:
                finish.set()
                await first
            assert first.result().status_code == 200
    blocked = await client.post(url + "/test", headers=headers())
    assert blocked.json()["message"] == "Connection disabled"
