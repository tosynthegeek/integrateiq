import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.infrastructure.database import create_engine
from integrateiq.main import create_app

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
            env.setenv("AUTH_BACKEND", "disabled")
            env.setenv("LOCAL_AUTH_TOKENS", "{}")
            env.setenv("APP_DEBUG", "false")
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
