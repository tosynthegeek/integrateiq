"""Run Chromium against the real API, worker, PostgreSQL and payment simulator."""

import asyncio
import os
import socket
from pathlib import Path

import pytest
import uvicorn
from httpx import AsyncClient
from workflow_helpers import FIRST, save, setup_draft, setup_orders

from integrateiq.core.config import Settings
from integrateiq.main import create_app
from integrateiq.workers.__main__ import run


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("TEST_DASHBOARD") != "1",
    reason="requires the frontend, Chromium and Compose payment simulator",
)
async def test_dashboard(client: AsyncClient, app_settings: Settings) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    orders_url, orders = await setup_orders(client, app_settings)
    await save(client, orders_url, orders)
    assert (await client.post(orders_url + "/publish", json=FIRST)).status_code == 200
    server = uvicorn.Server(
        uvicorn.Config(create_app(app_settings), access_log=False, log_level="warning")
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        env = {**os.environ, "TEST_API_PORT": str(sock.getsockname()[1])}
        async with asyncio.TaskGroup() as group:
            group.create_task(server.serve(sockets=[sock]))
            worker = group.create_task(run(app_settings, once=False))
            try:
                process = await asyncio.create_subprocess_exec(
                    "npm",
                    "run",
                    "test:e2e",
                    cwd=Path(__file__).resolve().parents[2] / "frontend",
                    env=env,
                )
                assert await process.wait() == 0
            finally:
                server.should_exit = True
                worker.cancel()
