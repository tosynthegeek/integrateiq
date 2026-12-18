"""Real external accounting transactions with independent platform checkpoints."""

import asyncio
import json
import os
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import asyncpg
import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from workflow_helpers import (
    CONNECTIONS,
    EXAMPLES,
    FIRST,
    Sessions,
    headers,
    save,
    setup_orders,
)

from integrateiq.connectors import postgres as pg
from integrateiq.core.config import Settings
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.modules.identity.seed import demo_id
from integrateiq.workers.__main__ import poll

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("TEST_ACCOUNTING_SIMULATOR") != "1",
        reason="requires the Compose accounting, ERP and payment services",
    ),
]

CONFIG = pg.PostgresConfig(
    protocol="postgresql", target="accounting", name="Ledger", secret_ref="ledger"
)
NORTH = demo_id("north")
PASSWORD = "ledger-local-only"


def database(settings: Settings, tenant: UUID = NORTH) -> pg.Accounting:
    settings.accounting_host = "127.0.0.1"
    settings.local_postgres_credentials[tenant] = {"ledger": SecretStr(PASSWORD)}
    return pg.Accounting(CONFIG, tenant, settings)


def entry() -> pg.Entry:
    return pg.Entry(
        order_id=uuid4().hex,
        payment_id="pay-001",
        amount_minor=12500,
        currency="USD",
        erp_reference="erp-42",
    )


async def test_concurrent_insert_immutable_content_and_tenant_scope(
    app_settings: Settings,
) -> None:
    db = database(app_settings)
    order = entry()
    assert await db.lookup(order) is None
    rows = await asyncio.gather(*(db.upsert(order, uuid4()) for _ in range(8)))
    assert len({row.reference for row in rows}) == 1
    changed = order.model_copy(update={"amount_minor": 12501})
    with pytest.raises(pg.Refused):
        await db.upsert(changed, uuid4())
    assert await db.lookup(order) == rows[0]
    other = database(app_settings, uuid4())
    assert await other.lookup(order) is None
    assert (await other.upsert(changed, uuid4())).reference != rows[0].reference
    assert (await db.lookup(order)) == rows[0]


async def test_limited_role_and_database_tenant_policy(app_settings: Settings) -> None:
    order = entry()
    await database(app_settings).upsert(order, uuid4())
    conn = await asyncpg.connect(
        host="127.0.0.1",
        port=55433,
        database="accounting",
        user="ledger_writer",
        password=PASSWORD,
        ssl=False,
        timeout=5,
        command_timeout=5,
    )
    try:
        for tenant, count in [(NORTH, 1), (uuid4(), 0)]:
            async with conn.transaction():
                await conn.fetchval(
                    "SELECT set_config('integrateiq.tenant',$1,true)", str(tenant)
                )
                # Omit the tenant predicate to exercise the database policy.
                assert (
                    await conn.fetchval(
                        "SELECT count(*) FROM accounting.order_ledger "
                        "WHERE order_id=$1",
                        order.order_id,
                    )
                    == count
                )
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM accounting.order_ledger WHERE false")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute(
                "UPDATE accounting.order_ledger SET amount_minor=0 WHERE false"
            )
    finally:
        await conn.close()


async def test_rollback_and_operation_key_conflict(app_settings: Settings) -> None:
    db = database(app_settings)
    order = entry()
    with patch.object(pg.Accounting, "_find", side_effect=pg.Refused):
        with pytest.raises(pg.Refused):
            await db.upsert(order, uuid4())
    assert await db.lookup(order) is None
    key = uuid4()
    saved = await db.upsert(order, key)
    duplicate = entry()
    with pytest.raises(pg.Refused):
        await db.upsert(duplicate, key)
    assert await db.lookup(duplicate) is None
    assert await db.lookup(order) == saved


async def setup_accounting(
    client: AsyncClient, settings: Settings
) -> tuple[str, dict[str, Any]]:
    url, draft = await setup_orders(client, settings)
    database(settings)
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


async def test_connection_approval_pinning_and_health(
    client: AsyncClient, app_settings: Settings
) -> None:
    url, draft = await setup_accounting(client, app_settings)
    step = draft["definition"]["steps"][-1]
    path = CONNECTIONS + "/" + step["connection_id"]
    assert (await client.post(path + "/test")).json() == {
        "healthy": True,
        "reason": "ok",
    }
    listing = await client.get(CONNECTIONS)
    assert PASSWORD not in listing.text and "postgresql" in listing.text
    assert (await client.get(path, headers=headers("tay", "south"))).status_code == 404
    assert (
        await client.post(
            CONNECTIONS, json=CONFIG.model_dump(), headers=headers("tay", "south")
        )
    ).status_code == 422
    assert (
        await client.patch(path, json={**FIRST, "base_url": "https://example.org"})
    ).status_code == 422
    assert (await client.patch(path, json={**FIRST, "timeout_seconds": 2})).json()[
        "revision"
    ] == 2
    assert (await client.get(path, params={"revision": 1})).json()[
        "timeout_seconds"
    ] == 5
    step["connection_id"] = draft["definition"]["steps"][1]["connection_id"]
    assert (await client.put(url + "/draft", json=draft)).status_code == 422
    app_settings.local_postgres_credentials.clear()
    assert (await client.post(path + "/test")).status_code == 422
    assert (
        await client.patch(path, json={"expected_revision": 2, "enabled": False})
    ).status_code == 200


async def test_worker_recovers_lost_commit_response_and_replays_without_duplicate(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_accounting(client, app_settings)
    await save(client, url, draft)
    preview = json.loads((EXAMPLES / "order-preview.json").read_text())
    with patch.object(pg.asyncpg, "connect", wraps=pg.asyncpg.connect) as calls:
        result = await client.post(url + "/dry-run", json=preview)
        assert result.status_code == 200, result.text
        assert result.json()[2]["mapped_input"]["amount_minor"] == 12500
        assert not any(
            call.kwargs.get("database") == "accounting" for call in calls.call_args_list
        )
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    event = {**preview["event"], "order_id": uuid4().hex}
    key = pg.LedgerKey(order_id=event["order_id"])
    db = database(app_settings)
    run = await submit(client, url, event)
    original = pg.Accounting.upsert
    sent = []

    async def lose_reply(
        accounting: pg.Accounting, order: pg.Entry, operation_key: UUID
    ) -> pg.Record:
        sent.append(await original(accounting, order, operation_key))
        raise OSError("unconfirmed local response")

    with patch.object(pg.Accounting, "upsert", lose_reply):
        await tick(sessions, app_settings, 3)
        assert len(sent) == 1 and await db.lookup(key) == sent[0]
        await tick(sessions, app_settings)
        history = await client.get(run)
        assert (
            PASSWORD not in history.text and str(sent[0].reference) not in history.text
        )
        assert event["order_id"] not in history.text
        assert history.json()["status"] == "succeeded", history.text
        attempts = history.json()["steps"][2]["attempts"]
        assert [(a["kind"], a["status"]) for a in attempts] == [
            ("write", "outcome_unknown"),
            ("verify", "succeeded"),
        ]
        assert all(a["http_status"] is None for a in attempts)
        params = {"mode": "replay", "target_version": 1}
        plan = (await client.get(run + "/replay-preview", params=params)).json()
        assert [w["action"] for w in plan["writes"]] == [
            "CreatePurchaseOrder",
            pg.UPSERT,
        ]
        body = {
            **params,
            "expected_generation": plan["expected_generation"],
            "request_id": str(uuid4()),
            "approved_writes": ["create_purchase_order"],
        }
        assert (await client.post(run + "/replay", json=body)).status_code == 409
        body["approved_writes"].append("record_accounting")
        child = await client.post(run + "/replay", json=body)
        assert child.status_code == 202, child.text
        await tick(sessions, app_settings, 3)
        replay = (await client.get("/api/v1/executions/" + child.json()["id"])).json()
        assert replay["status"] == "succeeded"
        assert [step["attempts"][0]["kind"] for step in replay["steps"]] == [
            "read",
            "reuse",
            "reuse",
        ]
        duplicate = await submit(client, url, event)
        await tick(sessions, app_settings, 3)
        assert (await client.get(duplicate)).json()["status"] == "succeeded"
        assert len(sent) == 1 and await db.lookup(key) == sent[0]

    lookup = draft["definition"]["steps"][2]
    lookup["operation"]["type"] = "sql_lookup"
    lookup["mapping"]["fields"] = {
        "order_id": {"from": "event.order_id", "required": True}
    }
    draft["definition"]["steps"] = [lookup]
    draft.update(FIRST)
    await save(client, url, draft)
    assert (
        await client.post(url + "/publish", json={"expected_revision": 2})
    ).status_code == 200
    for order_id, status in [(key.order_id, "succeeded"), (uuid4().hex, "failed")]:
        read = await submit(client, url, {"order_id": order_id})
        await tick(sessions, app_settings)
        assert (await client.get(read)).json()["status"] == status


async def test_disabled_pin_stops_write_and_resume_skips_erp(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_accounting(client, app_settings)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    event = json.loads((EXAMPLES / "order-preview.json").read_text())["event"]
    event["order_id"] = uuid4().hex
    path = CONNECTIONS + "/" + draft["definition"]["steps"][2]["connection_id"]
    run = await submit(client, url, event)
    await tick(sessions, app_settings, 2)
    assert (
        await client.patch(path, json={**FIRST, "enabled": False})
    ).status_code == 200
    await tick(sessions, app_settings)
    db = database(app_settings)
    key = pg.LedgerKey(order_id=event["order_id"])
    assert await db.lookup(key) is None
    history = (await client.get(run)).json()
    assert (
        history["partially_failed"]
        and history["failure_code"] == "connection_unavailable"
    )
    body = {
        "mode": "resume",
        "target_version": 1,
        "expected_generation": history["generation"],
        "approved_writes": ["record_accounting"],
    }
    assert (await client.post(run + "/replay", json=body)).status_code == 409
    assert (
        await client.patch(path, json={"expected_revision": 2, "enabled": True})
    ).status_code == 200
    assert (await client.post(run + "/replay", json=body)).status_code == 202
    await tick(sessions, app_settings)
    resumed = (await client.get(run)).json()
    assert resumed["status"] == "succeeded"
    assert resumed["steps"][:2] == history["steps"][:2]
    assert await db.lookup(key) is not None


async def test_column_type_drift_is_detected_before_insert(
    app_settings: Settings,
) -> None:
    db = database(app_settings)
    order = entry()
    changed = pg.FIND.replace("amount_minor,", "amount_minor::text AS amount_minor,")
    with (
        patch.object(pg, "FIND", changed),
        patch.object(pg.Accounting, "_find") as find,
    ):
        assert not (await db.health_check()).healthy
        with pytest.raises(pg.Refused):
            await db.upsert(order, uuid4())
        find.assert_not_called()
    assert await db.lookup(order) is None
