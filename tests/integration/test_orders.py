import asyncio
import json
import os
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from httpx import AsyncClient
from partner_helpers import stats
from workflow_helpers import (
    CONNECTIONS,
    EXAMPLES,
    FIRST,
    ROOT,
    Sessions,
    headers,
    save,
    setup_orders,
)

from integrateiq.connectors.soap import OrderReceipt, Orders
from integrateiq.core.config import Settings
from integrateiq.infrastructure.broker import DeadLetterReason
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.modules.assistant import queue
from integrateiq.workers.__main__ import poll
from integrateiq.workers.publisher import publish_next

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
live = pytest.mark.skipif(
    os.getenv("TEST_ERP_SIMULATOR") != "1",
    reason="requires the Compose payment and ERP simulators",
)


def preview() -> dict[str, Any]:
    return json.loads((EXAMPLES / "order-preview.json").read_text())


async def publish(client: AsyncClient, url: str, draft: dict[str, Any]) -> None:
    await save(client, url, draft)
    response = await client.post(url + "/publish", json=FIRST)
    assert response.status_code == 200, response.text


async def submit(client: AsyncClient, url: str, event: dict[str, Any]) -> str:
    response = await client.post(
        url + "/executions", headers={"Idempotency-Key": uuid4().hex}, json=event
    )
    assert response.status_code == 202, response.text
    return "/api/v1/executions/" + response.json()["execution_id"]


async def tick(sessions: Sessions, settings: Settings, count: int = 1) -> None:
    for _ in range(count):
        await poll(sessions, LocalBroker(sessions), settings, once=True)


async def test_preview_and_protocol_pins(
    client: AsyncClient, app_settings: Settings
) -> None:
    url, draft = await setup_orders(client, app_settings)
    payment, create = draft["definition"]["steps"]
    soap_id = create["connection_id"]
    create["connection_id"] = payment["connection_id"]
    assert (await client.put(url + "/draft", json=draft)).status_code == 422
    create["connection_id"] = soap_id
    await publish(client, url, draft)
    response = await client.post(url + "/dry-run", json=preview())
    assert response.status_code == 200, response.text
    assert response.json()[1]["mapped_input"] == {
        "PurchaseOrderID": "PO-001",
        "Amount": "125.00",
        "CurrencyCode": "USD",
        "CustomerName": "A & B",
    }
    catalog = (await client.get(ROOT + "/published")).json()
    assert (
        next(item for item in catalog if url.endswith(item["id"]))["payment_only"]
        is False
    )
    for invalid in ["bad id", "x" * 65]:
        request = preview()
        request["event"]["order_id"] = invalid
        failure = await client.post(url + "/dry-run", json=request)
        assert failure.status_code == 422 and "invalid_order" in failure.text


@live
async def test_changed_soap_contract_opens_incident(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_orders(client, app_settings)
    await publish(client, url, draft)
    order_id = "SCHEMA-" + uuid4().hex
    run = await submit(client, url, {**preview()["event"], "order_id": order_id})
    await tick(sessions, app_settings, 2)
    assert await stats(order_id) == {"creates": 1, "orders": 0, "lookups": 0}
    assert (await client.get(run)).json()["failure_code"] == "soap_contract_mismatch"
    [incident] = (await client.get("/api/v1/incidents")).json()
    assert (
        incident["connector"] == "soap" and incident["code"] == "soap_contract_mismatch"
    )
    assert incident["step_id"] == draft["definition"]["steps"][1]["id"]
    response = await client.get("/api/v1/incidents/" + incident["id"])
    assert order_id not in response.text and "A & B" not in response.text
    assert run.endswith(response.json()["occurrences"][0]["execution_id"])
    metrics = (await client.get("/api/v1/metrics/summary")).json()
    assert metrics["connector_latency"]["soap"]["samples"] == 1
    assert metrics["connector_latency"]["rest"]["p95_ms"] >= 0


@live
async def test_response_loss_reconciles_once_and_reuses_proof(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_orders(client, app_settings)
    await publish(client, url, draft)
    order_id = "DROP-" + uuid4().hex
    event = {**preview()["event"], "order_id": order_id}
    run = await submit(client, url, event)
    await tick(sessions, app_settings, 2)
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 0}
    await tick(sessions, app_settings)
    history = await client.get(run)
    assert order_id not in history.text and "A & B" not in history.text
    assert history.json()["status"] == "succeeded", history.text
    write, verify = history.json()["steps"][1]["attempts"]
    assert write["kind"] == "write" and write["status"] == "outcome_unknown"
    assert verify["kind"] == "verify" and verify["http_status"] == 200
    assert write["trace_id"] != verify["trace_id"]
    again = await submit(client, url, event)
    await tick(sessions, app_settings, 2)
    repeated = (await client.get(again)).json()
    assert repeated["status"] == "succeeded"
    assert repeated["steps"][1]["attempts"][0]["kind"] == "reuse"
    conflict = await submit(client, url, {**event, "customer": {"name": "changed"}})
    await tick(sessions, app_settings, 2)
    assert (await client.get(conflict)).json()["failure_code"] == "effect_conflict"
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 1}


@live
@pytest.mark.parametrize(
    ("prefix", "changes", "failure", "creates"),
    [
        ("REJECT-", {}, "write_rejected", 1),
        ("UNPAID-", {"payment_id": "pay-002"}, "payment_not_paid", 0),
        ("BAD-", {"customer": {"name": "bad\u0001text"}}, "invalid_order", 0),
    ],
)
async def test_invalid_orders_never_applied(
    client: AsyncClient,
    sessions: Sessions,
    app_settings: Settings,
    prefix: str,
    changes: dict[str, Any],
    failure: str,
    creates: int,
) -> None:
    url, draft = await setup_orders(client, app_settings)
    await publish(client, url, draft)
    order_id = prefix + uuid4().hex
    run = await submit(
        client, url, {**preview()["event"], **changes, "order_id": order_id}
    )
    await tick(sessions, app_settings, 2)
    history = (await client.get(run)).json()
    assert history["failure_code"] == failure, history
    assert history["status"] == "failed"
    if creates:
        assert history["steps"][1]["attempts"][0]["http_status"] == 500
    assert await stats(order_id) == {"creates": creates, "orders": 0, "lookups": 0}


@live
async def test_revocation_blocks_recovery_io(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_orders(client, app_settings)
    await publish(client, url, draft)
    order_id = "DROP-" + uuid4().hex
    run = await submit(client, url, {**preview()["event"], "order_id": order_id})
    await tick(sessions, app_settings, 2)
    connection = CONNECTIONS + "/" + draft["definition"]["steps"][1]["connection_id"]
    disabled = await client.patch(connection, json={**FIRST, "enabled": False})
    assert disabled.status_code == 200
    await tick(sessions, app_settings)
    assert (await client.get(run)).json()["status"] == "outcome_unknown"
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 0}


@live
async def test_create_and_explicit_lookup(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_orders(client, app_settings)
    await publish(client, url, draft)
    order_id = "PO-" + uuid4().hex
    run = await submit(client, url, {**preview()["event"], "order_id": order_id})
    await tick(sessions, app_settings, 2)
    assert (await client.get(run)).json()["status"] == "succeeded"

    lookup = draft["definition"]["steps"][1]
    lookup["id"] = "find_order"
    lookup["operation"]["action"] = "GetPurchaseOrder"
    lookup["mapping"] = {
        "fields": {"PurchaseOrderID": {"from": "event.order_id", "required": True}}
    }
    draft["definition"]["steps"] = [lookup]
    draft.update(FIRST)
    await save(client, url, draft)
    response = await client.post(url + "/publish", json={"expected_revision": 2})
    assert response.status_code == 200
    run = await submit(client, url, {"order_id": order_id})
    await tick(sessions, app_settings)
    assert (await client.get(run)).json()["status"] == "succeeded"
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 1}
    run = await submit(client, url, {"order_id": uuid4().hex})
    await tick(sessions, app_settings)
    assert (await client.get(run)).json()["failure_code"] == "order_not_found"

    draft.update(expected_revision=2)
    draft["definition"]["trigger"] = {"type": "gateway"}
    await save(client, url, draft)
    response = await client.post(url + "/publish", json={"expected_revision": 3})
    assert response.status_code == 200
    response = await client.post(
        "/api/v1/gateway/" + url.split("/")[-1],
        headers={"Idempotency-Key": "lookup"},
        json={"order_id": order_id},
    )
    assert response.status_code == 200, response.text
    output = response.json()["output"]
    assert output["PurchaseOrderID"] == order_id and output["Reference"]
    assert "CustomerName" not in output
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 2}


def add_lookup(draft: dict[str, Any]) -> None:
    steps = draft["definition"]["steps"]
    create = steps[1]
    steps.append(
        {
            **create,
            "id": "find_order",
            "operation": {**create["operation"], "action": "GetPurchaseOrder"},
            "mapping": {
                "fields": {
                    "PurchaseOrderID": {"from": "event.order_id", "required": True}
                }
            },
        }
    )


@live
@pytest.mark.parametrize("drop", [False, True])
async def test_redrive_after_order_never_repeats_a_write(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, drop: bool
) -> None:
    url, draft = await setup_orders(client, app_settings)
    if not drop:
        add_lookup(draft)
    await publish(client, url, draft)
    order_id = ("DROP-" if drop else "PO-") + uuid4().hex
    run = await submit(client, url, {**preview()["event"], "order_id": order_id})
    await tick(sessions, app_settings, 2)
    broker = LocalBroker(sessions)
    assert await publish_next(sessions, broker)
    delivery = await broker.receive()
    assert delivery
    await broker.dead_letter(delivery, DeadLetterReason.DELIVERY_LIMIT)
    path = f"/api/v1/dead-letters/{delivery.message.message_id}/redrive"
    command = {"expected_generation": delivery.message.generation}
    assert (await client.post(path, json=command)).status_code == 202
    await tick(sessions, app_settings)
    assert (await client.get(run)).json()["status"] == "succeeded"
    assert (await client.post(path, json=command)).status_code == 409
    assert await stats(order_id) == {"orders": 1, "creates": 1, "lookups": 1}


@live
@pytest.mark.parametrize("drop", [False, True])
async def test_cancel_in_flight_preserves_partner_evidence(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, drop: bool
) -> None:
    url, draft = await setup_orders(client, app_settings)
    add_lookup(draft)
    await publish(client, url, draft)
    order_id = ("DROP-" if drop else "PO-") + uuid4().hex
    run = await submit(client, url, {**preview()["event"], "order_id": order_id})
    await tick(sessions, app_settings)
    received = asyncio.Event()
    release = asyncio.Event()
    original = Orders.call

    async def hold_result(orders: Orders, *args: Any) -> OrderReceipt:
        try:
            return await original(orders, *args)
        finally:
            received.set()
            await release.wait()

    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        with patch.object(Orders, "call", hold_result):
            group.create_task(tick(sessions, app_settings))
            await received.wait()
            assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 0}
            cancelled = await client.post(run + "/cancel", headers=headers("sam"))
            assert (
                cancelled.status_code == 202 and cancelled.json()["status"] == "running"
            )
            release.set()
    await tick(sessions, app_settings)
    history = (await client.get(run)).json()
    assert history["status"] == ("outcome_unknown" if drop else "cancelled")
    assert len(history["steps"]) == 2 and history["cancel_requested"]
    assert history["steps"][1]["status"] == ("outcome_unknown" if drop else "succeeded")
    if drop:
        command = {
            "mode": "replay",
            "target_version": 1,
            "expected_generation": 2,
            "approved_writes": ["create_purchase_order"],
            "request_id": str(uuid4()),
        }
        assert (await client.post(run + "/replay", json=command)).status_code == 409
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 0}


@live
async def test_resume_only_failed_lookup_and_replay_reuses_confirmed_order(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_orders(client, app_settings)
    add_lookup(draft)
    await publish(client, url, draft)
    order_id = "PO-" + uuid4().hex
    run = await submit(client, url, {**preview()["event"], "order_id": order_id})
    await tick(sessions, app_settings, 2)
    connection = CONNECTIONS + "/" + draft["definition"]["steps"][1]["connection_id"]
    assert (
        await client.patch(connection, json={**FIRST, "enabled": False})
    ).status_code == 200
    await tick(sessions, app_settings)
    history = (await client.get(run)).json()
    assert (
        history["partially_failed"]
        and history["failure_code"] == "connection_unavailable"
    )
    params = {"mode": "resume", "target_version": 1}
    body = {
        **params,
        "expected_generation": history["generation"],
        "approved_writes": [],
    }
    assert (await client.post(run + "/replay", json=body)).status_code == 409
    assert (
        await client.patch(connection, json={"expected_revision": 2, "enabled": True})
    ).status_code == 200
    plan = (await client.get(run + "/replay-preview", params=params)).json()
    assert plan["start_step"] == "find_order" and plan["writes"] == []
    assert (await client.post(run + "/replay", json=body)).status_code == 202
    await tick(sessions, app_settings)
    resumed = (await client.get(run)).json()
    assert resumed["status"] == "succeeded" and not resumed["partially_failed"]
    assert resumed["steps"][:2] == history["steps"][:2]
    params["mode"] = "replay"
    plan = (await client.get(run + "/replay-preview", params=params)).json()
    assert plan["writes"][0]["action"] == "CreatePurchaseOrder"
    command = {
        **params,
        "request_id": str(uuid4()),
        "expected_generation": plan["expected_generation"],
        "approved_writes": [],
    }
    assert (await client.post(run + "/replay", json=command)).status_code == 409
    command["approved_writes"] = ["create_purchase_order"]
    new = await client.post(run + "/replay", json=command)
    assert new.status_code == 202, new.text
    await tick(sessions, app_settings, 3)
    replayed = (await client.get("/api/v1/executions/" + new.json()["id"])).json()
    assert replayed["status"] == "succeeded"
    assert replayed["steps"][1]["attempts"][0]["kind"] == "reuse"
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 2}

    # A changed connection origin would bypass the original business key.
    app_settings.soap_allowed_origins.append("https://erp.example")
    changed = await client.patch(
        connection, json={"expected_revision": 3, "base_url": "https://erp.example"}
    )
    assert changed.status_code == 200
    draft["definition"]["steps"][1]["connection_revision"] = 4
    draft.update(FIRST)
    await save(client, url, draft)
    assert (
        await client.post(url + "/publish", json={"expected_revision": 2})
    ).status_code == 200
    command.update(target_version=2, request_id=str(uuid4()))
    assert (await client.post(run + "/replay", json=command)).status_code == 409


@live
async def test_corrected_version_keeps_paid_step_and_audits_approval(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_orders(client, app_settings)
    payment, create = draft["definition"]["steps"]
    field = create["mapping"]["fields"]["CustomerName"]
    field["from"] = "event.customer.absent"
    await publish(client, url, draft)
    order_id = uuid4().hex
    source = await submit(client, url, {**preview()["event"], "order_id": order_id})
    await tick(sessions, app_settings, 2)
    original = (await client.get(source)).json()
    assert (
        original["status"] == "failed" and original["steps"][0]["status"] == "succeeded"
    )
    [incident] = (await client.get("/api/v1/incidents")).json()
    root = "/api/v1/proposals"
    body = {"incident_id": incident["id"], "occurrence": 1, **FIRST}
    assert (await client.post(root, json=body)).status_code == 409

    async def publish_next(revision: int) -> None:
        draft["expected_revision"] = revision - 1
        await save(client, url, draft)
        result = await client.post(
            url + "/publish", json={"expected_revision": revision}
        )
        assert result.status_code == 200, result.text

    # A changed, already verified prefix cannot be carried forward.
    field["from"] = "event.customer.name"
    assertions = payment.pop("assert")
    await publish_next(2)
    assert (await client.post(root, json=body)).status_code == 409
    payment["assert"] = assertions
    field["from"] = "event.customer.still_missing"
    await publish_next(3)
    assert (await client.post(root, json=body)).status_code == 409
    field["from"] = "event.customer.name"
    await publish_next(4)
    app_settings.ai_backend = "fixture"
    endpoint = "/api/v1/incidents/" + incident["id"] + "/diagnose"
    docs = "/api/v1/documents"
    guide = await client.post(
        docs,
        json={
            "title": "ERP mapping",
            "content": "Review the source field.",
            "approved": True,
        },
    )
    assert guide.status_code == 201
    report = (await client.post(endpoint, json=FIRST)).json()
    assert await queue.process(sessions, app_settings)
    chats = "/api/v1/assistant/conversations"
    chat = (await client.post(chats)).json()
    comparison = await client.post(
        f"{chats}/{chat['id']}/messages",
        json={
            "expected_revision": 0,
            "question": "Compare published versions",
            "scope": {"workflow_id": incident["workflow_id"], "base": 1, "target": 4},
        },
    )
    assert (
        "mappings changed 1" in comparison.text
        and "CustomerName" not in comparison.text
    )
    assert (
        await client.post(root, json={**body, "diagnosis_id": str(uuid4())})
    ).status_code == 409
    body["diagnosis_id"] = report["id"]

    async def request_plan() -> str:
        result = await client.post(root, json=body, headers=headers("sam"))
        assert result.status_code == 201, result.text
        plan = result.json()["plan"]
        assert plan["citation"]["diagnosis_id"] == report["id"]
        assert f"incident:{incident['id']}:1" in plan["citation"]["evidence_ids"]
        assert plan["carried"] == [payment["id"]]
        assert [item["step_id"] for item in plan["writes"]] == [create["id"]]
        assert order_id not in result.text and "A & B" not in result.text
        return root + "/" + result.json()["id"]

    path = await request_plan()
    second = {"expected_revision": 2}
    assert (await client.post(path + "/apply", json=second)).status_code == 409
    assert (
        await client.post(path + "/approve", json=FIRST, headers=headers("sam"))
    ).status_code == 403
    assert (
        await client.post(
            path + "/approve", json=FIRST, headers=headers("tay", "south")
        )
    ).status_code == 404
    assert (await client.post(path + "/approve", json=FIRST)).status_code == 200
    # Revoking a reference invalidates approval before dispatch.
    assert (
        await client.delete(f"{docs}/{guide.json()['id']}?expected_version=1")
    ).status_code == 204
    assert (await client.post(path + "/apply", json=second)).status_code == 409
    report = (await client.post(endpoint, json=FIRST)).json()
    assert await queue.process(sessions, app_settings)
    body["diagnosis_id"] = report["id"]
    # Editing an approved request creates a separate revision-one plan.
    old = path
    body["replaces"] = old.rsplit("/", 1)[1]
    path = await request_plan()
    assert path != old
    assert (await client.post(old + "/apply", json=second)).status_code == 409
    assert (await client.post(path + "/apply", json=second)).status_code == 409
    assert (await client.post(root, json=body)).status_code == 409
    assert (await client.post(path + "/approve", json=FIRST)).status_code == 200
    body.pop("replaces")
    draft["definition"]["retry_policy"] = {"max_attempts": 4}
    await publish_next(5)
    assert (await client.post(path + "/apply", json=second)).status_code == 409
    path = await request_plan()
    assert (await client.post(path + "/approve", json=FIRST)).status_code == 200
    assert (await client.post(path + "/apply", json=FIRST)).status_code == 409
    assert (
        await client.post(path + "/apply", json=second, headers=headers("sam"))
    ).status_code == 403
    assert (
        await client.post(
            source + "/replay",
            json={
                "mode": "replay",
                "expected_generation": original["generation"],
                "target_version": 5,
                "approved_writes": [create["id"]],
                "request_id": str(uuid4()),
            },
        )
    ).status_code == 409
    results = await asyncio.gather(
        *(client.post(path + "/apply", json=second) for _ in range(3))
    )
    assert sorted(r.status_code for r in results) == [202, 409, 409]
    accepted = next(r.json() for r in results if r.status_code == 202)
    assert accepted["approved_by"] == accepted["applied_by"] != accepted["requested_by"]
    run = "/api/v1/executions/" + accepted["execution_id"]
    assert (await client.get(run)).json()["status"] == "pending"
    await tick(sessions, app_settings)
    now = (await client.get(run)).json()
    assert now["status"] == "succeeded" and now["workflow_version"] == 5
    assert now["replay_of"] == original["id"] and now["steps"][0]["attempts"] == []
    assert (await client.get(source)).json() == original
    assert await stats(order_id) == {"orders": 1, "creates": 1, "lookups": 0}
