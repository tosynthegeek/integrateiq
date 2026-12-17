import json
from pathlib import Path
from typing import Any

from httpx import AsyncClient

from integrateiq.modules.identity.seed import demo_id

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


async def setup_draft(client: AsyncClient) -> tuple[str, dict[str, Any]]:
    client.headers.update(headers())
    connection = await client.post(
        "/api/v1/connections",
        json={"name": "Payments", "base_url": "http://127.0.0.1:18080"},
    )
    assert connection.status_code == 201
    workflow = await client.post(ROOT, json={"name": "Order check"})
    assert workflow.status_code == 201
    assert workflow.json()["draft_revision"] == 0
    draft = json.loads((EXAMPLES / "payment-workflow.json").read_text())
    draft["definition"]["steps"][0]["connection_id"] = connection.json()["id"]
    return ROOT + "/" + workflow.json()["id"], draft


async def save(client: AsyncClient, url: str, draft: dict[str, Any]) -> None:
    response = await client.put(url + "/draft", json=draft)
    assert response.status_code == 200, response.text
    assert response.json()["draft_revision"] == draft["expected_revision"] + 1
