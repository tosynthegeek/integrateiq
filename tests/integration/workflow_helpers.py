import json
from pathlib import Path
from typing import Any
from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure.broker import Message
from integrateiq.modules.executions.models import Outbox
from integrateiq.modules.identity.seed import demo_id

ERP = "http://127.0.0.1:18081"
CONNECTIONS = "/api/v1/connections"
ROOT = "/api/v1/workflows"
EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
FIRST = {"expected_revision": 1}


def headers(user: str = "alex", tenant: str = "north") -> dict[str, str]:
    return {
        "Authorization": f"Bearer test-secret-{user}",
        "X-Organization-ID": str(demo_id(tenant)),
    }


def fixture() -> dict[str, Any]:
    return json.loads((EXAMPLES / "payment-preview.json").read_text())


async def setup_draft(
    client: AsyncClient, *, name: str = "Order check", tenant: str = "north"
) -> tuple[str, dict[str, Any]]:
    client.headers.update(headers("tay" if tenant == "south" else "alex", tenant))
    connection = await client.post(
        CONNECTIONS,
        json={"name": "Payments", "base_url": "http://127.0.0.1:18080"},
    )
    assert connection.status_code == 201
    workflow = await client.post(ROOT, json={"name": name})
    assert workflow.status_code == 201
    assert workflow.json()["draft_revision"] == 0
    draft = json.loads((EXAMPLES / "payment-workflow.json").read_text())
    draft["definition"]["steps"][0]["connection_id"] = connection.json()["id"]
    return ROOT + "/" + workflow.json()["id"], draft


async def setup_orders(
    client: AsyncClient, settings: Settings, tenant: str = "north"
) -> tuple[str, dict[str, Any]]:
    settings.soap_allowed_origins = [ERP]
    url, payment = await setup_draft(
        client, name="Create purchase order", tenant=tenant
    )
    draft = json.loads((EXAMPLES / "order-workflow.json").read_text())
    connection = await client.post(
        CONNECTIONS, json={"name": "Orders", "protocol": "soap", "base_url": ERP}
    )
    assert connection.status_code == 201, connection.text
    steps = draft["definition"]["steps"]
    steps[0]["connection_id"] = payment["definition"]["steps"][0]["connection_id"]
    steps[1]["connection_id"] = connection.json()["id"]
    return url, draft


async def save(client: AsyncClient, url: str, draft: dict[str, Any]) -> None:
    response = await client.put(url + "/draft", json=draft)
    assert response.status_code == 200, response.text
    assert response.json()["draft_revision"] == draft["expected_revision"] + 1


type Sessions = async_sessionmaker[AsyncSession]


async def submit(
    client: AsyncClient, sessions: Sessions, *, max_attempts: int = 3
) -> Message:
    url, draft = await setup_draft(client)
    draft["definition"]["retry_policy"] = {
        "max_attempts": max_attempts,
        "jitter": False,
    }
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    response = await client.post(
        url + "/executions",
        headers={"Idempotency-Key": "order-42"},
        json=fixture()["event"],
    )
    assert response.status_code == 202
    execution_id = UUID(response.json()["execution_id"])
    async with sessions() as db:
        row = (
            await db.scalars(
                select(Outbox).where(
                    Outbox.organization_id == demo_id("north"),
                    Outbox.execution_id == execution_id,
                )
            )
        ).one()
        return Message(
            row.organization_id,
            row.id,
            execution_id,
            1,
            "execution.requested",
            row.due_at,
        )
