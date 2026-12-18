"""Run Chromium against the real API, worker, PostgreSQL and payment simulator."""

import asyncio
import os
import socket
from pathlib import Path

import pytest
import uvicorn
from entra_helpers import Directory
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from workflow_helpers import FIRST, save, setup_draft, setup_orders

from integrateiq.core.config import Settings
from integrateiq.main import create_app
from integrateiq.workers import diagnostics
from integrateiq.workers.__main__ import run


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("TEST_DASHBOARD") != "1",
    reason="requires the frontend, Chromium and Compose payment simulator",
)
@pytest.mark.parametrize("entra", [False, True])
async def test_dashboard(
    client: AsyncClient, app_settings: Settings, session: AsyncSession, entra: bool
) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    orders_url, orders = await setup_orders(client, app_settings)
    await save(client, orders_url, orders)
    assert (await client.post(orders_url + "/publish", json=FIRST)).status_code == 200
    app_settings.ai_backend = "fixture"
    app = create_app(app_settings)
    extra = {}
    spec = "executions.spec.ts"
    if entra:
        directory = Directory(app_settings)
        await directory.provision(session)
        app = create_app(directory.settings)
        app.state.entra._load = directory.load
        spec = "entra.spec.ts"
        extra = {
            "TEST_ACCESS_TOKEN": directory.token(),
        }
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        env = {**os.environ, **extra, "TEST_API_PORT": str(sock.getsockname()[1])}
        async with asyncio.TaskGroup() as group:
            group.create_task(server.serve(sockets=[sock]))
            worker = group.create_task(run(app_settings, once=False))
            diagnostic = group.create_task(diagnostics.run(app_settings, once=False))
            try:
                process = await asyncio.create_subprocess_exec(
                    "npm",
                    "run",
                    "test:e2e",
                    "--",
                    spec,
                    cwd=Path(__file__).resolve().parents[2] / "frontend",
                    env=env,
                )
                assert await process.wait() == 0
            finally:
                server.should_exit = True
                worker.cancel()
                diagnostic.cancel()
