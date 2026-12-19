import asyncio
import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from partner_helpers import LOGISTICS, NORTH
from pydantic import SecretStr
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from workflow_helpers import Sessions

from integrateiq.connectors import sftp
from integrateiq.connectors.sftp import asyncssh
from integrateiq.core.config import RestCredential, Settings
from integrateiq.infrastructure.database import create_engine
from integrateiq.infrastructure.local_broker import LocalJob
from integrateiq.main import create_app
from integrateiq.modules.assistant.models import (
    Chunk,
    Conversation,
    Diagnosis,
    Document,
)
from integrateiq.modules.executions.models import (
    BusinessEffect,
    Execution,
    Outbox,
    StepAttempt,
    StepExecution,
)
from integrateiq.modules.identity.seed import demo_id, seed
from integrateiq.modules.incidents.models import (
    Alert,
    AlertPolicy,
    Incident,
    Occurrence,
)
from integrateiq.modules.incidents.proposals import Proposal

# Never take the test database host or name from the developer's environment.
LOCAL_SERVER = "integrateiq:localdev@127.0.0.1:55432"


@pytest.fixture(scope="module")
def simulator_keys() -> Iterator[Path]:
    """Use temporary copies of the local simulator credentials and host pin."""
    with TemporaryDirectory() as directory:
        for tenant in ("north", "south"):
            subprocess.run(
                [
                    "docker",
                    "compose",
                    "cp",
                    f"logistics-sftp:/app/.local/sftp-keys/{demo_id(tenant)}",
                    directory,
                ],
                check=True,
                timeout=60,
            )
        yield Path(directory)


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
            env.setenv("BROKER_BACKEND", "local")
            env.setenv("SERVICE_BUS_QUEUE", "executions")
            env.setenv("AUTH_BACKEND", "disabled")
            env.setenv("LOCAL_AUTH_TOKENS", "{}")
            env.setenv("APP_DEBUG", "false")
            env.setenv("LOCAL_WEBHOOK_ENDPOINTS", "{}")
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


@pytest.fixture
def app_settings(migrated_database: Settings, tmp_path: Path) -> Settings:
    return Settings(
        local_storage_path=tmp_path,
        app_env="test",
        database_url=migrated_database.database_url,
        auth_backend="local_dev",
        rest_allowed_origins=["http://127.0.0.1:18080", "https://partner.example"],
        local_rest_credentials={
            demo_id("north"): {
                "payments": RestCredential(
                    origin="https://partner.example",
                    auth_type="bearer",
                    value=SecretStr("private-bearer"),
                )
            }
        },
        local_auth_tokens={
            name: SecretStr(f"test-secret-{name}")
            for name in ("alex", "sam", "tay", "unseeded")
        },
    )


@pytest_asyncio.fixture
async def client(
    app_settings: Settings, session: AsyncSession
) -> AsyncIterator[AsyncClient]:
    await seed(session)
    await session.commit()
    app = create_app(app_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as http,
    ):
        yield http


@pytest_asyncio.fixture
async def sessions(session: AsyncSession) -> AsyncIterator[Sessions]:
    # Queue tests poll across tenants in their disposable module database.
    factory = async_sessionmaker(session.bind)
    yield factory
    async with factory.begin() as db:
        for model in (
            Conversation,
            Diagnosis,
            Chunk,
            Document,
            Proposal,
            Alert,
            Occurrence,
            Incident,
            AlertPolicy,
        ):
            await db.execute(delete(model))
        await db.execute(delete(LocalJob))
        await db.execute(delete(Outbox))
        await db.execute(delete(StepAttempt))
        await db.execute(delete(StepExecution))
        await db.execute(delete(Execution))
        await db.execute(delete(BusinessEffect))


@pytest_asyncio.fixture
async def partner(
    tmp_path: Path, app_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[sftp.Logistics]:
    root = tmp_path / "partner"
    root.mkdir()
    keys = tmp_path / "keys" / str(NORTH)
    keys.mkdir(parents=True)
    host = asyncssh.generate_private_key("ssh-ed25519")
    host.write_public_key(keys / "host.pub")
    identity = asyncssh.generate_private_key("ssh-ed25519")
    identity.write_private_key(keys / "logistics.key")

    class Server(asyncssh.SSHServer):
        def public_key_auth_supported(self) -> bool:
            return True

        def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
            return username == str(NORTH) and key == identity.convert_to_public()

    async with await asyncssh.listen(
        "127.0.0.1",
        0,
        server_factory=Server,
        server_host_keys=[host],
        sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=bytes(root)),
        config=None,
    ) as listener:
        monkeypatch.setattr(sftp, "LOCAL_PORT", listener.get_port())
        app_settings.sftp_host = "127.0.0.1"
        app_settings.local_sftp_keys = keys.parent
        yield sftp.Logistics(LOGISTICS, NORTH, app_settings)
