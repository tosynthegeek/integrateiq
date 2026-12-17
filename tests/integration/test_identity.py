import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.infrastructure.database import create_engine
from integrateiq.main import create_app
from integrateiq.modules.identity.models import Membership, Organization, User

pytestmark = pytest.mark.integration

# Never take the test database host or name from the developer's environment.
LOCAL_SERVER = "integrateiq:localdev@127.0.0.1:55432"


async def administer(statement: str) -> None:
    connection = await asyncpg.connect(f"postgresql://{LOCAL_SERVER}/postgres")
    try:
        await connection.execute(statement)
    finally:
        await connection.close()


@pytest.fixture(scope="module")
def empty_database() -> Iterator[Settings]:
    name = f"integrateiq_test_{uuid4().hex}"
    asyncio.run(administer(f'CREATE DATABASE "{name}"'))
    try:
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", f"postgresql+asyncpg://{LOCAL_SERVER}/{name}")
            env.setenv("APP_ENV", "test")
            yield Settings()
    finally:
        asyncio.run(administer(f'DROP DATABASE "{name}"'))


@pytest.fixture(scope="module")
def migrated_database(empty_database: Settings) -> Settings:
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    command.check(config)
    command.downgrade(config, "base")
    with TestClient(create_app(empty_database)) as client:
        assert client.get("/health/ready").status_code == 503
        assert client.get("/health/live").status_code == 200
    command.upgrade(config, "head")
    return empty_database


@pytest_asyncio.fixture
async def session(migrated_database: Settings) -> AsyncIterator[AsyncSession]:
    engine = create_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


def test_migrated_database_is_ready(migrated_database: Settings) -> None:
    with TestClient(create_app(migrated_database)) as client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready"}


@pytest.mark.asyncio
async def test_roles_are_scoped_to_each_organization(session: AsyncSession) -> None:
    first, second = Organization(name="A"), Organization(name="B")
    user = User(issuer="local", subject="1", display_name="Alex")
    session.add_all([first, second, user])
    await session.flush()
    assert first.status == "active"
    assert first.created_at.tzinfo is not None
    session.add_all(
        [
            Membership(organization_id=first.id, user_id=user.id, role="admin"),
            Membership(organization_id=second.id, user_id=user.id, role="viewer"),
        ]
    )
    await session.flush()
    for org, role in [(first, "admin"), (second, "viewer")]:
        membership = await session.get(Membership, (org.id, user.id))
        assert membership is not None and membership.role == role


@pytest.mark.asyncio
async def test_cross_tenant_membership_reference_fails(session: AsyncSession) -> None:
    first, second = Organization(name="A"), Organization(name="B")
    user = User(issuer="local", subject="1", display_name="Alex")
    session.add_all([first, second, user])
    await session.flush()
    session.add(Membership(organization_id=first.id, user_id=user.id, role="admin"))
    await session.flush()
    # Exercise the composite FK future tenant-owned records will use.
    await session.execute(
        text("""
        CREATE TABLE scoped_actions (
            org uuid NOT NULL, actor uuid NOT NULL,
            FOREIGN KEY (org, actor) REFERENCES memberships (organization_id, user_id)
        )
    """)
    )
    insert = text("INSERT INTO scoped_actions VALUES (:org, :actor)")
    await session.execute(insert, {"org": first.id, "actor": user.id})
    with pytest.raises(IntegrityError) as error:
        await session.execute(insert, {"org": second.id, "actor": user.id})
    assert getattr(error.value.orig, "sqlstate", None) == "23503"


@pytest.mark.asyncio
@pytest.mark.parametrize("violation", ["duplicate", "role", "organization", "user"])
async def test_invalid_memberships(session: AsyncSession, violation: str) -> None:
    org = Organization(name="A")
    user = User(issuer="local", subject="1", display_name="Alex")
    session.add_all([org, user])
    await session.flush()
    if violation == "duplicate":
        session.add(Membership(organization_id=org.id, user_id=user.id, role="viewer"))
        await session.flush()
    session.add(
        Membership(
            organization_id=uuid4() if violation == "organization" else org.id,
            user_id=uuid4() if violation == "user" else user.id,
            role="unknown" if violation == "role" else "admin",
        )
    )
    with pytest.raises(IntegrityError) as error:
        await session.flush()
    expected = {"duplicate": "23505", "role": "23514"}.get(violation, "23503")
    assert getattr(error.value.orig, "sqlstate", None) == expected


@pytest.mark.asyncio
async def test_external_identity_is_unique_per_issuer(session: AsyncSession) -> None:
    for issuer in ["local", "other"]:
        session.add(User(issuer=issuer, subject="1", display_name="Alex"))
    await session.flush()
    session.add(User(issuer="local", subject="1", display_name="Different name"))
    with pytest.raises(IntegrityError, match="uq_users_identity"):
        await session.flush()
