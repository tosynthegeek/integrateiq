"""Signed order demonstration using real local partners and the worker queue."""

import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from partner_helpers import LOGISTICS, NORTH, database, setup_shipping, stats, tick
from pydantic import SecretStr
from sqlalchemy import select
from workflow_helpers import EXAMPLES, FIRST, Sessions, headers, save

from integrateiq.connectors import postgres as pg
from integrateiq.connectors import rest, sftp, shipments
from integrateiq.core.config import Settings, WebhookEndpoint
from integrateiq.modules.assistant import queue
from integrateiq.modules.executions.models import StepExecution

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("TEST_ORDER_DEMO") != "1", reason="requires all four Compose partners"
    ),
]
STEPS = [
    "verify_payment",
    "create_purchase_order",
    "record_accounting",
    "deliver_shipment",
]


async def publish(
    client: AsyncClient, settings: Settings, event: dict[str, Any]
) -> UUID:
    url, draft = await setup_shipping(client, settings)
    draft["definition"]["trigger"] = {
        "type": "webhook",
        "event_type": "order.completed",
    }
    await save(client, url, draft)
    preview = json.loads((EXAMPLES / "order-preview.json").read_text())
    preview["event"] = event["data"]
    result = await client.post(url + "/dry-run", json=preview)
    assert result.status_code == 200, result.text
    assert [step["status"] for step in result.json()] == ["passed"] * 4
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    endpoint = uuid4()
    settings.local_webhook_endpoints[endpoint] = WebhookEndpoint(
        organization_id=NORTH,
        workflow_id=UUID(url.split("/")[-1]),
        secret=SecretStr(secrets.token_hex(32)),
    )
    return endpoint


async def submit_signed(
    client: AsyncClient, endpoint: UUID, secret: SecretStr, event: dict[str, Any]
) -> str:
    body = json.dumps(event).encode()
    stamp = str(int(time.time()))
    signed = f"{endpoint}.{stamp}.".encode() + body
    signature = hmac.digest(secret.get_secret_value().encode(), signed, "sha256").hex()
    url = f"/webhooks/v1/{endpoint}"
    request_headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": stamp,
        "X-Webhook-Signature": "sha256=" + signature,
    }
    client.headers.clear()
    invalid = await client.post(url, headers=request_headers, content=body + b" ")
    assert invalid.status_code == 401
    first = await client.post(url, headers=request_headers, content=body)
    assert first.status_code == 202, first.text
    duplicate = await client.post(url, headers=request_headers, content=body)
    assert duplicate.status_code == 202 and duplicate.json() == first.json()
    client.headers.update(headers())
    print("Signed order accepted. Duplicate delivery returned the same execution.")
    return "/api/v1/executions/" + first.json()["execution_id"]


async def resume_shipment(
    client: AsyncClient, run: str, history: dict[str, Any]
) -> None:
    assert (
        history["partially_failed"] and history["failure_code"] == "write_access_denied"
    )
    assert history["steps"][-1]["status"] == "failed"
    assert history["next_attempt_at"] is None
    restart = await client.get(
        run + "/replay-preview", params={"mode": "replay", "target_version": 1}
    )
    assert restart.status_code == 409
    params = {"mode": "resume", "target_version": 1}
    review = await client.get(
        run + "/replay-preview", params=params, headers=headers("sam")
    )
    assert review.status_code == 200, review.text
    plan = review.json()
    assert plan["start_step"] == "deliver_shipment"
    assert [(w["step_id"], w["action"]) for w in plan["writes"]] == [
        ("deliver_shipment", sftp.UPLOAD)
    ]
    command = {
        **params,
        "expected_generation": plan["expected_generation"],
        "approved_writes": ["deliver_shipment"],
    }
    assert (
        await client.post(run + "/replay", json=command, headers=headers("sam"))
    ).status_code == 403
    response = await client.post(run + "/replay", json=command)
    assert response.status_code == 202 and response.json()["id"] == history["id"]
    assert (await client.post(run + "/replay", json=command)).status_code == 409
    print(
        "SFTP access denied before publication. Admin approved only deliver_shipment."
    )


async def diagnose_schema(
    client: AsyncClient,
    sessions: Sessions,
    settings: Settings,
    order_id: str,
    history: dict[str, Any],
) -> None:
    assert (
        history["status"] == "failed"
        and history["failure_code"] == "soap_contract_mismatch"
    )
    assert [s["status"] for s in history["steps"]] == ["succeeded", "failed"]
    [incident] = (await client.get("/api/v1/incidents")).json()
    assert incident["code"] == "soap_contract_mismatch"
    docs = json.loads((EXAMPLES / "contract-guide.json").read_text())
    reference = await client.post("/api/v1/documents", json=docs)
    assert reference.status_code == 201
    root = "/api/v1/incidents/" + incident["id"]
    response = await client.post(root + "/diagnose", json=FIRST, headers=headers("sam"))
    assert response.status_code == 202
    assert await queue.process(sessions, settings)
    report = (await client.get(root + "/diagnosis")).json()
    assert report["status"] == "complete"
    result = report["result"]
    assert result["category"] == "schema_mismatch" and result["requires_approval"]
    ids = [source["id"] for source in result["citations"]]
    assert f"doc:{reference.json()['id']}:1:1" in ids
    assert any(key.startswith("attempt:") for key in ids)
    assert order_id not in str(result)
    body = {
        "incident_id": incident["id"],
        "occurrence": 1,
        "diagnosis_id": report["id"],
        **FIRST,
    }
    assert (await client.post("/api/v1/proposals", json=body)).status_code == 409
    assert await stats(order_id) == {"creates": 1, "orders": 0, "lookups": 0}
    assert await database(settings).lookup(pg.LedgerKey(order_id=order_id)) is None
    logistics = sftp.Logistics(LOGISTICS, NORTH, settings)
    assert await logistics.download(shipments.Key(order_id=order_id)) is None
    print("ERP rejected the contract. No order, ledger row or shipment was created.")
    print("Fixture hypothesis ·", result["hypothesis"])
    print("Review ·", result["proposed_action"]["description"])
    print("Sources ·", ", ".join(ids))
    print("Recovery blocked. The pinned v1 contract cannot send CostCenter.")


@pytest.mark.parametrize("scenario", ["happy", "sftp-denied", "erp-schema"])
async def test_signed_order(
    client: AsyncClient,
    sessions: Sessions,
    app_settings: Settings,
    simulator_keys: Path,
    scenario: str,
) -> None:
    app_settings.sftp_host = "127.0.0.1"
    app_settings.local_sftp_keys = simulator_keys
    logistics = sftp.Logistics(LOGISTICS, NORTH, app_settings)
    denied = scenario == "sftp-denied"
    if scenario == "erp-schema":
        app_settings.ai_backend = "fixture"
    prefix = {"happy": "PO-", "sftp-denied": "HOLD-", "erp-schema": "SCHEMA-"}[scenario]
    order_id = prefix + "d3a0" + uuid4().hex[4:]
    event = json.loads((EXAMPLES / "order-completed.json").read_text())
    event["id"] = "evt-" + order_id
    event["data"]["order_id"] = order_id
    endpoint = await publish(client, app_settings, event)
    registration = app_settings.local_webhook_endpoints[endpoint]
    run = await submit_signed(client, endpoint, registration.secret, event)
    history = (await client.get(run)).json()
    assert history["status"] == "pending" and history["steps"] == []
    if scenario == "erp-schema":
        await tick(sessions, app_settings, 2)
        await diagnose_schema(
            client, sessions, app_settings, order_id, (await client.get(run)).json()
        )
        return
    key = shipments.Key(order_id=order_id)
    ledger = database(app_settings)
    lookup = pg.LedgerKey(order_id=order_id)

    # Count calls through to the real transports. A unique row alone could hide
    # repeated INSERT ... ON CONFLICT calls.
    with (
        patch.object(rest, "get_payment", wraps=rest.get_payment) as payments,
        patch.object(
            pg.Accounting, "upsert", autospec=True, side_effect=pg.Accounting.upsert
        ) as writes,
        patch.object(
            sftp.asyncssh.SFTPClient,
            "rename",
            autospec=True,
            side_effect=sftp.asyncssh.SFTPClient.rename,
        ) as renames,
    ):
        for position, step_id in enumerate(STEPS, 1):
            await tick(sessions, app_settings)
            history = (await client.get(run)).json()
            assert history["trigger"] == "webhook"
            assert [s["step_id"] for s in history["steps"]] == STEPS[:position]
            print(f"{position}. {step_id} {history['steps'][-1]['status']}")
            if step_id != STEPS[-1]:
                assert history["steps"][-1]["status"] == "succeeded", history
        record = await ledger.lookup(lookup)
        assert (
            record and record.amount_minor == 12500 and record.payment_id == "pay-001"
        )
        if denied:
            assert renames.call_count == 0 and await logistics.download(key) is None
            await resume_shipment(client, run, history)
            await tick(sessions, app_settings)
            resumed = (await client.get(run)).json()
            assert resumed["steps"][:3] == history["steps"][:3]
            assert [a["status"] for a in resumed["steps"][3]["attempts"]] == [
                "failed",
                "succeeded",
            ]
            history = resumed
        assert history["status"] == "succeeded", history
        assert payments.await_count == writes.call_count == renames.call_count == 1
    assert await stats(order_id) == {"creates": 1, "orders": 1, "lookups": 0}
    assert await ledger.lookup(lookup) == record
    delivered = await logistics.download(key)
    assert delivered and delivered.customer_name == event["data"]["customer"]["name"]
    assert delivered.erp_reference == record.erp_reference
    assert delivered.ledger_reference == str(record.reference)
    async with sessions() as session:
        outputs = (
            await session.scalars(
                select(StepExecution.output)
                .where(
                    StepExecution.organization_id == NORTH,
                    StepExecution.execution_id == UUID(history["id"]),
                )
                .order_by(StepExecution.position)
            )
        ).all()
    assert [o["external_reference"] for o in outputs[1:] if o] == [
        record.erp_reference,
        str(record.reference),
        delivered.digest,
    ]
    print(
        "Verified one payment read, one ERP creation, one ledger insert "
        "and one shipment rename."
    )
