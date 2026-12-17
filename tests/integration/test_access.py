import json
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.main import create_app
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.identity.seed import demo_id, seed
from integrateiq.modules.identity.service import rename_organization

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NORTH, SOUTH = demo_id("north"), demo_id("south")


def auth(subject: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test-secret-{subject}"}


@pytest_asyncio.fixture
async def client(
    migrated_database: Settings, session: AsyncSession
) -> AsyncIterator[AsyncClient]:
    await seed(session)
    await session.commit()
    settings = Settings(
        app_env="test",
        database_url=migrated_database.database_url,
        auth_backend="local_dev",
        local_auth_tokens={
            name: SecretStr(f"test-secret-{name}")
            for name in ("alex", "sam", "tay", "unseeded")
        },
    )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as http,
    ):
        yield http


@pytest.mark.parametrize("subject", [None, "unknown", "unseeded"])
async def test_invalid_identity(client: AsyncClient, subject: str | None) -> None:
    response = await client.get("/api/v1/me", headers=auth(subject) if subject else {})
    assert response.status_code == 401
    assert response.json()["correlation_id"] == response.headers["X-Correlation-ID"]


@pytest.mark.parametrize(
    ("subject", "org", "role"), [("sam", NORTH, "operator"), ("tay", SOUTH, "admin")]
)
async def test_profile_only_lists_callers_organizations(
    client: AsyncClient, subject: str, org: UUID, role: str
) -> None:
    response = await client.get(
        "/api/v1/me",
        headers={**auth(subject), "X-Organization-ID": str(SOUTH), "X-Role": "admin"},
    )
    assert response.status_code == 200
    profile = response.json()
    assert profile["id"] == str(demo_id(subject))
    assert set(profile) == {"id", "display_name", "memberships"}
    (membership,) = profile["memberships"]
    assert membership["organization"]["id"] == str(org)
    assert membership["role"] == role
    assert "workflows:run" in membership["permissions"]
    assert ("changes:approve" in membership["permissions"]) == (role == "admin")


async def test_permissions_are_per_membership(client: AsyncClient) -> None:
    response = await client.get("/api/v1/me", headers=auth("alex"))
    permissions = {
        UUID(item["organization"]["id"]): item["permissions"]
        for item in response.json()["memberships"]
    }
    assert "organization:manage" in permissions[NORTH]
    assert permissions[SOUTH] == ["operations:read"]


@pytest.mark.parametrize(
    ("subject", "org", "status"),
    [
        ("sam", NORTH, 403),
        ("alex", SOUTH, 403),
        ("tay", NORTH, 404),
        ("sam", SOUTH, 404),
    ],
)
async def test_denied_rename_leaves_no_changes(
    client: AsyncClient, session: AsyncSession, subject: str, org: UUID, status: int
) -> None:
    before = await session.scalar(
        select(Organization.name).where(Organization.id == org)
    )
    response = await client.patch(
        f"/api/v1/organizations/{org}",
        headers={**auth(subject), "X-Role": "admin"},
        json={"name": "Forbidden name"},
    )
    assert response.status_code == status
    assert before == await session.scalar(
        select(Organization.name).where(Organization.id == org)
    )
    assert (
        await session.scalar(
            select(AuditEvent).where(
                AuditEvent.correlation_id == UUID(response.headers["X-Correlation-ID"])
            )
        )
        is None
    )


async def test_admin_change_is_audited_once_and_logs_are_redacted(
    client: AsyncClient, session: AsyncSession, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"/api/v1/organizations/{NORTH}?private=hidden-value"
    payload = {"name": "Confidential Store"}
    response = await client.patch(url, json=payload, headers=auth("alex"))
    assert response.status_code == 200
    assert response.json() == {"id": str(NORTH), **payload}
    correlation_id = response.headers["X-Correlation-ID"]
    logs = capsys.readouterr().out
    assert all(
        secret not in logs
        for secret in ("test-secret-alex", "hidden-value", payload["name"], str(NORTH))
    )
    event = json.loads(logs.strip().splitlines()[-1])
    assert set(event) == {
        "event",
        "method",
        "route",
        "status",
        "correlation_id",
        "duration_ms",
        "timestamp",
        "level",
    }
    assert event["correlation_id"] == correlation_id
    assert event["route"] == "/api/v1/organizations/{organization_id}"
    assert event["status"] == 200

    repeated = await client.patch(url, json=payload, headers=auth("alex"))
    assert repeated.status_code == 200
    events = (
        await session.scalars(
            select(AuditEvent).where(AuditEvent.organization_id == NORTH)
        )
    ).all()
    assert len(events) == 1
    record = events[0]
    assert record.action == "organization.renamed"
    assert record.changed_fields == ["name"]
    assert record.correlation_id == UUID(correlation_id)
    assert record.actor_id == demo_id("alex")
    assert record.entity_id == NORTH
    assert (
        await session.scalar(select(Organization.name).where(Organization.id == NORTH))
        == payload["name"]
    )


async def test_invalid_body_is_not_echoed(client: AsyncClient) -> None:
    response = await client.patch(
        f"/api/v1/organizations/{NORTH}",
        headers=auth("alex"),
        json={"name": "  ", "role": "secret-value"},
    )
    assert response.status_code == 422
    assert "secret-value" not in response.text


async def test_disabled_tenant_is_hidden(
    client: AsyncClient, session: AsyncSession
) -> None:
    org = await session.get(Organization, SOUTH)
    assert org is not None
    org.status = "disabled"
    await session.commit()
    try:
        response = await client.get("/api/v1/me", headers=auth("tay"))
        assert response.json()["memberships"] == []
        response = await client.patch(
            f"/api/v1/organizations/{SOUTH}",
            headers=auth("tay"),
            json={"name": "Disabled"},
        )
        assert response.status_code == 404
    finally:
        org.status = "active"
        await session.commit()


async def test_audit_failure_rolls_back_change(session: AsyncSession) -> None:
    await seed(session)
    await session.commit()
    before = await session.scalar(
        select(Organization.name).where(Organization.id == NORTH)
    )
    await rename_organization(
        session, demo_id("alex"), NORTH, "Should roll back", uuid4()
    )
    await session.flush()
    session.add(
        AuditEvent(
            organization_id=NORTH,
            actor_id=demo_id("tay"),
            action="invalid",
            entity_type="organization",
            entity_id=NORTH,
            changed_fields=[],
            correlation_id=uuid4(),
        )
    )
    with pytest.raises(IntegrityError, match="fk_audit_events_actor"):
        await session.commit()
    await session.rollback()
    assert before == await session.scalar(
        select(Organization.name).where(Organization.id == NORTH)
    )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET action='edited'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ],
)
async def test_audit_is_append_only(session: AsyncSession, statement: str) -> None:
    with pytest.raises(DBAPIError, match="append-only"):
        await session.execute(text(statement))
