import asyncio
import json
import os
from unittest.mock import patch
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from workflow_helpers import (
    FIRST,
    Sessions,
    fixture,
    headers,
    save,
    setup_draft,
    setup_orders,
)

from integrateiq.connectors import rest
from integrateiq.core.config import Settings
from integrateiq.modules.executions.models import Execution, Outbox, StepAttempt
from integrateiq.modules.executions.service import recover
from integrateiq.modules.triggers import gateway

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ROOT = "/api/v1/gateway/"
KEY = {"Idempotency-Key": "lookup-1"}
EVENT = fixture()["event"]
PAYMENT = fixture()["fixtures"]["verify_payment"]
GOOD = rest.PaymentResponse(200, json.dumps(PAYMENT).encode())


async def publish(client: AsyncClient) -> str:
    url, draft = await setup_draft(client)
    draft["definition"]["trigger"] = {"type": "gateway"}
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    assert (
        await client.post(url + "/executions", headers=KEY, json=EVENT)
    ).status_code == 409
    return ROOT + url.split("/")[-1]


async def test_gateway_deduplicates_inflight_and_lost_responses(
    client: AsyncClient, sessions: Sessions
) -> None:
    path = await publish(client)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(*args: object) -> rest.PaymentResponse:
        entered.set()
        await release.wait()
        return GOOD

    with patch.object(rest, "get_payment", side_effect=slow) as call:
        first = asyncio.create_task(client.post(path, json=EVENT, headers=KEY))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            duplicate = await client.post(path, json=EVENT, headers=KEY)
            assert (
                duplicate.status_code == 202 and duplicate.json()["status"] == "running"
            )
        finally:
            release.set()
        done = await first
        assert done.status_code == 200 and done.json()["output"] == PAYMENT
        assert done.json()["execution_id"] == duplicate.json()["execution_id"]
        retry = await client.post(path, json=EVENT, headers=KEY)
        assert retry.json() == done.json() and done.json()["trace_id"]
        call.assert_awaited_once()
    assert (
        await client.post(path, json={**EVENT, "payment_id": "other"}, headers=KEY)
    ).status_code == 409
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Outbox)) == 0
        assert await db.scalar(select(func.count()).select_from(StepAttempt)) == 1


@pytest.mark.parametrize("deadline", [True, False])
async def test_gateway_failure_never_queues(
    client: AsyncClient, sessions: Sessions, deadline: bool
) -> None:
    path = await publish(client)

    async def fail(*args: object) -> rest.PaymentResponse:
        if deadline:
            await asyncio.sleep(5)
        return rest.PaymentResponse(503, error="temporary_http", transient=True)

    with (
        patch.object(gateway, "DEADLINE_SECONDS", 1),
        patch.object(rest, "get_payment", side_effect=fail) as call,
    ):
        response = await client.post(path, json=EVENT, headers=KEY)
        assert response.status_code == (504 if deadline else 502), response.text
        data = response.json()
        assert (
            data["trace_id"] and data["status"] == "failed" and data["output"] is None
        )
        assert data["error_code"] == (
            "deadline_exceeded" if deadline else "temporary_http"
        )
        assert (await client.post(path, json=EVENT, headers=KEY)).json() == data
        call.assert_awaited_once()
    url = "/api/v1/executions/" + data["execution_id"]
    timeline = (await client.get(url)).json()
    assert timeline["trigger"] == "gateway" and timeline["retry_count"] == 0
    assert timeline["steps"][0]["attempts"][0]["trace_id"] == data["trace_id"]
    assert (
        await client.get(url + "/replay-preview?mode=replay&target_version=1")
    ).status_code == 409
    async with sessions.begin() as db:
        assert await recover(db) == 0
        assert await db.scalar(select(Outbox)) is None


async def test_gateway_rejects_unregistered_targets_and_writes(
    client: AsyncClient, app_settings: Settings, sessions: Sessions
) -> None:
    path = await publish(client)
    assert (
        await client.post(path, headers={**KEY, **headers("alex", "south")}, json=EVENT)
    ).status_code == 403
    assert (
        await client.post(path, headers={**KEY, **headers("tay", "south")}, json=EVENT)
    ).status_code == 404
    assert (
        await client.post(
            path, headers=KEY, json={**EVENT, "url": "https://other.example"}
        )
    ).status_code == 422
    assert (
        await client.post(path, headers={**KEY, "Expected-Version": "2"}, json=EVENT)
    ).status_code == 409
    assert (await client.post(path, json=EVENT)).status_code == 422
    for invalid in (
        {"order_id": "PO-123"},
        {**EVENT, "total_minor": True},
        {**EVENT, "payment_id": "../invalid"},
    ):
        assert (await client.post(path, headers=KEY, json=invalid)).status_code == 422
    url, draft = await setup_orders(client, app_settings)
    draft["definition"]["trigger"] = {"type": "gateway"}
    assert (await client.put(url + "/draft", json=draft)).status_code == 422
    draft["definition"]["steps"] = draft["definition"]["steps"][1:]
    assert (await client.put(url + "/draft", json=draft)).status_code == 422
    manual, doc = await setup_draft(client)
    await save(client, manual, doc)
    await client.post(manual + "/publish", json=FIRST)
    assert (
        await client.post(ROOT + manual.split("/")[-1], headers=KEY, json=EVENT)
    ).status_code == 409
    async with sessions() as db:
        assert await db.scalar(select(Execution)) is None


@pytest.mark.skipif(os.getenv("TEST_ERP_SIMULATOR") != "1", reason="requires ERP")
async def test_gateway_real_soap_read(
    client: AsyncClient, app_settings: Settings, sessions: Sessions
) -> None:
    url, draft = await setup_orders(client, app_settings)
    step = draft["definition"]["steps"][1]
    step["operation"]["action"] = "GetPurchaseOrder"
    step["mapping"] = {
        "fields": {"PurchaseOrderID": {"from": "event.order_id", "required": True}}
    }
    draft["definition"].update(trigger={"type": "gateway"}, steps=[step])
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    result = await client.post(
        ROOT + url.split("/")[-1], headers=KEY, json={"order_id": uuid4().hex}
    )
    assert (
        result.status_code == 502 and result.json()["error_code"] == "order_not_found"
    )
    assert result.json()["trace_id"]


@pytest.mark.skipif(
    os.getenv("TEST_PAYMENT_SIMULATOR") != "1", reason="requires payments"
)
async def test_gateway_real_payment(client: AsyncClient, sessions: Sessions) -> None:
    path = await publish(client)
    execution_ids: set[str] = set()
    for actor in ("sam", "alex"):
        result = await client.post(path, headers={**headers(actor), **KEY}, json=EVENT)
        assert result.status_code == 200, result.text
        assert result.json()["output"] == PAYMENT
        execution_ids.add(result.json()["execution_id"])
    assert len(execution_ids) == 2


async def test_abandoned_gateway_expires_without_requeue(
    client: AsyncClient, sessions: Sessions
) -> None:
    path = await publish(client)
    entered = asyncio.Event()

    async def blocked(*args: object) -> rest.PaymentResponse:
        entered.set()
        await asyncio.sleep(10)
        return GOOD

    with patch.object(rest, "get_payment", side_effect=blocked) as call:
        request = asyncio.create_task(client.post(path, headers=KEY, json=EVENT))
        await asyncio.wait_for(entered.wait(), 3)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        async with sessions.begin() as db:
            run = (await db.scalars(select(Execution))).one()
            assert run.status == "running" and run.deadline_at == run.lease_expires_at
            await db.execute(
                update(Execution).values(
                    deadline_at=func.now(), lease_expires_at=func.now()
                )
            )
            assert await recover(db) == 1
            assert await db.scalar(select(Outbox)) is None
        result = await client.post(path, headers=KEY, json=EVENT)
        assert result.status_code == 504 and result.json()["trace_id"]
        call.assert_awaited_once()
