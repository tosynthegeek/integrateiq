"""Exercise recovery decisions with the same locks and dispatches as the worker."""

import asyncio
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from workflow_helpers import (
    FIRST,
    Sessions,
    fixture,
    headers,
    save,
    setup_draft,
    submit,
)

from integrateiq.core.config import Settings
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.executions import runner, service
from integrateiq.modules.executions.models import Execution, Outbox, TriggerEvent
from integrateiq.workers.__main__ import poll

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
RUN = "/api/v1/executions/"
RESUME = {
    "mode": "resume",
    "target_version": 1,
    "expected_generation": 1,
    "approved_writes": [],
}


def replay() -> dict[str, Any]:
    return {**RESUME, "mode": "replay", "request_id": str(uuid4())}


async def tick(sessions: Sessions, settings: Settings) -> None:
    await poll(sessions, LocalBroker(sessions), settings, once=True)


async def test_cancel_pending_is_audited_once_and_stale_delivery_is_harmless(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    url = RUN + str(msg.execution_id)
    for identity, status in [
        (headers("tay", "south"), 404),
        (headers("alex", "south"), 403),
    ]:
        assert (
            await client.post(url + "/cancel", headers=identity)
        ).status_code == status
    results = await asyncio.gather(
        *(client.post(url + "/cancel", headers=headers("sam")) for _ in range(3))
    )
    assert all(
        r.status_code == 202 and r.json()["status"] == "cancelled" for r in results
    )
    assert (await client.get(RUN.rstrip("/"), params={"status": "cancelled"})).json()[
        0
    ]["id"] == str(msg.execution_id)
    async with sessions.begin() as db:
        assert await service.claim(db, msg, uuid4()) is None
        audit = (
            await db.scalars(
                select(AuditEvent).where(AuditEvent.entity_id == msg.execution_id)
            )
        ).one()
        assert audit.action == "execution.cancel_requested"
        assert str(audit.correlation_id) in {
            r.headers["X-Correlation-ID"] for r in results
        }


@pytest.mark.parametrize("expire", [False, True])
async def test_cancel_between_claim_and_intent_or_expired_lease(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, expire: bool
) -> None:
    msg = await submit(client, sessions)
    url = RUN + str(msg.execution_id)
    async with sessions.begin() as db:
        lease = await service.claim(db, msg, uuid4())
        assert lease
    response = await client.post(url + "/cancel")
    assert (
        response.json()["cancel_requested"] and response.json()["status"] == "running"
    )
    if expire:
        async with sessions.begin() as db:
            await db.execute(update(Execution).values(lease_expires_at=func.now()))
            assert await service.recover(db) == 1
    else:
        with patch.object(runner.rest, "get_payment") as outbound:
            result = await runner.execute(sessions, app_settings, lease)
            outbound.assert_not_called()
        async with sessions.begin() as db:
            await service.finish(db, lease, result)
    history = (await client.get(url)).json()
    assert history["status"] == "cancelled" and not history["steps"]


async def test_cancel_retry_wait(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    msg = await submit(client, sessions)
    url = RUN + str(msg.execution_id)
    with patch.object(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        return_value=httpx.Response(503),
    ):
        await tick(sessions, app_settings)
    assert (await client.get(url)).json()["status"] == "retry_wait"
    result = await client.post(url + "/cancel")
    assert (
        result.json()["status"] == "cancelled"
        and result.json()["next_attempt_at"] is None
    )
    step = (await client.get(url)).json()["steps"][0]
    assert step["status"] == "cancelled" and step["attempts"][0]["http_status"] == 503


async def test_resume_is_generation_fenced_and_keeps_the_original_deadline(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    msg = await submit(client, sessions)
    url = RUN + str(msg.execution_id)
    payment = fixture()["fixtures"]["verify_payment"]
    with patch.object(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        return_value=httpx.Response(200, json={**payment, "status": "pending"}),
    ):
        await tick(sessions, app_settings)
    async with sessions() as db:
        original = await db.scalar(select(Execution.deadline_at))
    assert (
        await client.post(url + "/replay", json=RESUME, headers=headers("sam"))
    ).status_code == 403
    assert (
        await client.post(url + "/replay", json={**RESUME, "target_version": 2})
    ).status_code == 409
    results = await asyncio.gather(
        *(client.post(url + "/replay", json=RESUME) for _ in range(3))
    )
    assert sorted(r.status_code for r in results) == [202, 409, 409]
    async with sessions.begin() as db:
        assert await service.claim(db, msg, uuid4()) is None
        assert await db.scalar(select(Execution.deadline_at)) == original
        assert await db.scalar(select(Execution.finished_at)) is None
        assert await db.scalar(select(func.count()).select_from(Outbox)) == 2
    with patch.object(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        return_value=httpx.Response(200, json=payment),
    ):
        await tick(sessions, app_settings)
    history = (await client.get(url)).json()
    assert history["generation"] == 2 and history["status"] == "succeeded"
    [incident] = (await client.get("/api/v1/incidents")).json()
    detail = (await client.get("/api/v1/incidents/" + incident["id"])).json()
    [failure] = detail["occurrences"]
    assert failure["generation"] == 1 and failure["execution_id"] == str(
        msg.execution_id
    )
    assert (await client.get("/api/v1/metrics/summary")).json()["success_rate"] == 1
    assert [a["status"] for a in history["steps"][0]["attempts"]] == [
        "failed",
        "succeeded",
    ]
    assert (await client.post(url + "/cancel")).status_code == 409


@pytest.mark.parametrize("reason", ["budget", "deadline", "unknown", "corrupt"])
async def test_unsafe_resume_is_rejected(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, reason: str
) -> None:
    msg = await submit(client, sessions, max_attempts=1 if reason == "budget" else 3)
    url = RUN + str(msg.execution_id)
    payment = fixture()["fixtures"]["verify_payment"]
    with patch.object(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        return_value=httpx.Response(200, json={**payment, "status": "pending"}),
    ):
        await tick(sessions, app_settings)
    async with sessions.begin() as db:
        if reason == "deadline":
            await db.execute(update(Execution).values(deadline_at=func.now()))
        if reason == "unknown":
            await db.execute(update(Execution).values(status="outcome_unknown"))
        if reason == "corrupt":
            await db.execute(
                update(TriggerEvent)
                .where(
                    TriggerEvent.organization_id == msg.organization_id,
                    TriggerEvent.id
                    == select(Execution.trigger_event_id)
                    .where(Execution.id == msg.execution_id)
                    .scalar_subquery(),
                )
                .values(input_hash=bytes(32))
            )
    assert (await client.post(url + "/replay", json=RESUME)).status_code == 409
    if reason in ("unknown", "corrupt"):
        assert (await client.post(url + "/replay", json=replay())).status_code == 409
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Outbox)) == 1


async def test_linked_replay_is_atomic_and_original_submission_remains_idempotent(
    client: AsyncClient, sessions: Sessions
) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    event = {**fixture()["event"], "private_value": "x" * 70000}

    async def send() -> str:
        result = await client.post(
            url + "/executions", json=event, headers={"Idempotency-Key": "initial"}
        )
        return result.json()["execution_id"]

    source = await send()
    path = RUN + source
    assert (await client.post(path + "/replay", json=replay())).status_code == 409
    assert (await client.post(path + "/cancel")).status_code == 202
    draft.update(FIRST)
    draft["definition"]["steps"][0]["id"] = "recheck"
    draft["definition"]["steps"][0]["assert"] = []
    await save(client, url, draft)
    assert (
        await client.post(url + "/publish", json={"expected_revision": 2})
    ).status_code == 200
    preview = await client.get(
        path + "/replay-preview",
        params={"mode": "replay", "target_version": 2},
        headers=headers("sam"),
    )
    assert preview.json()["start_step"] == "recheck" and preview.json()["writes"] == []
    body = {**replay(), "target_version": 2}
    assert (
        await client.post(path + "/replay", json=body, headers=headers("sam"))
    ).status_code == 403
    assert (
        await client.post(path + "/replay", json=body, headers=headers("tay", "south"))
    ).status_code == 404
    results = await asyncio.gather(
        *(client.post(path + "/replay", json=body) for _ in range(3))
    )
    assert all(r.status_code == 202 for r in results)
    (child,) = {r.json()["id"] for r in results}
    assert child != source
    assert await send() == source
    assert (
        await client.post(path + "/replay", json={**body, "approved_writes": ["extra"]})
    ).status_code == 409
    assert (
        await client.post(path + "/replay", json={**body, "target_version": 1})
    ).status_code == 409
    detail = await client.get(RUN + child)
    assert "private_value" not in detail.text
    assert (
        detail.json()["replay_of"] == source and detail.json()["workflow_version"] == 2
    )
    assert (await client.get(path)).json()["status"] == "cancelled"
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Outbox)) == 2
        audit = (
            await db.scalars(
                select(AuditEvent).where(AuditEvent.entity_id == UUID(child))
            )
        ).one()
        assert audit.action == "execution.replayed"


async def test_migration_preserves_original_and_rejects_loss_of_cancellation(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions)
    result = await client.post(RUN + str(msg.execution_id) + "/cancel")
    assert result.status_code == 202
    with pytest.raises(DBAPIError, match="Cannot discard recovery history"):
        await asyncio.to_thread(command.downgrade, Config("alembic.ini"), "0009")
    assert (await client.get(RUN + str(msg.execution_id))).json()[
        "status"
    ] == "cancelled"
