"""Shared local partner workflow setup and worker probes."""

import json
from typing import Any
from uuid import UUID, uuid4

from httpx import AsyncClient
from pydantic import SecretStr
from workflow_helpers import CONNECTIONS, ERP, EXAMPLES, Sessions, setup_orders

from integrateiq.connectors import postgres as pg
from integrateiq.connectors import sftp
from integrateiq.core.config import Settings
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.modules.identity.seed import demo_id
from integrateiq.workers.__main__ import poll

CONFIG = pg.PostgresConfig(
    protocol="postgresql", target="accounting", name="Ledger", secret_ref="ledger"
)
LOGISTICS = sftp.SftpConfig(
    protocol="sftp", name="Logistics", target="shipments", secret_ref="logistics"
)
NORTH = demo_id("north")
PASSWORD = "ledger-local-only"


def database(settings: Settings, tenant: UUID = NORTH) -> pg.Accounting:
    settings.accounting_host = "127.0.0.1"
    settings.local_postgres_credentials[tenant] = {"ledger": SecretStr(PASSWORD)}
    return pg.Accounting(CONFIG, tenant, settings)


async def setup_accounting(
    client: AsyncClient, settings: Settings, tenant: str = "north"
) -> tuple[str, dict[str, Any]]:
    url, draft = await setup_orders(client, settings, tenant)
    database(settings, demo_id(tenant))
    created = await client.post(CONNECTIONS, json=CONFIG.model_dump())
    assert created.status_code == 201, created.text
    assert PASSWORD not in created.text and "ledger_writer" not in created.text
    step = json.loads((EXAMPLES / "accounting-step.json").read_text())
    step["connection_id"] = created.json()["id"]
    draft["definition"]["steps"].append(step)
    return url, draft


async def tick(sessions: Sessions, settings: Settings, count: int = 1) -> None:
    for _ in range(count):
        await poll(sessions, LocalBroker(sessions), settings, once=True)


async def submit(client: AsyncClient, url: str, event: dict[str, Any]) -> str:
    response = await client.post(
        url + "/executions", json=event, headers={"Idempotency-Key": uuid4().hex}
    )
    assert response.status_code == 202, response.text
    return "/api/v1/executions/" + response.json()["execution_id"]


async def stats(order_id: str, tenant: UUID = NORTH) -> dict[str, int]:
    async with AsyncClient(base_url=ERP, trust_env=False) as erp:
        response = await erp.get(
            "/stats/" + order_id,
            headers={"X-Organization-ID": str(tenant)},
        )
        assert response.status_code == 200
        return response.json()


async def register_logistics(client: AsyncClient) -> str:
    created = await client.post(CONNECTIONS, json=LOGISTICS.model_dump())
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def setup_shipping(
    client: AsyncClient, settings: Settings, tenant: str = "north"
) -> tuple[str, dict[str, Any]]:
    url, draft = await setup_accounting(client, settings, tenant)
    step = json.loads((EXAMPLES / "shipment-step.json").read_text())
    step["connection_id"] = await register_logistics(client)
    draft["definition"]["steps"].append(step)
    return url, draft
