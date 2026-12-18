"""Concurrent incident grouping, evidence deduplication and operator boundaries."""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import func, select, update
from workflow_helpers import (
    FIRST,
    Sessions,
    fixture,
    headers,
    save,
    setup_draft,
    submit,
)

from integrateiq.infrastructure.broker import Message
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.executions import service
from integrateiq.modules.executions.models import Execution, Outbox
from integrateiq.modules.executions.service import Outcome, Result
from integrateiq.modules.identity.seed import demo_id
from integrateiq.modules.incidents.models import Alert, Incident, Occurrence

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ROOT = "/api/v1/incidents"
METRICS = "/api/v1/metrics/summary"
POLICY = ROOT + "/alert-policy"
NORTH = demo_id("north")
FAIL = Result(Outcome.FAILED, error_code="payment_not_paid")


async def batch(client: AsyncClient, sessions: Sessions, count: int) -> list[Message]:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    for _ in range(count):
        result = await client.post(
            url + "/executions",
            headers={"Idempotency-Key": uuid4().hex},
            json=fixture()["event"],
        )
        assert result.status_code == 202
    async with sessions() as db:
        return [
            Message(NORTH, row.id, row.execution_id, 1, row.message_type, row.due_at)
            for row in await db.scalars(select(Outbox).filter_by(organization_id=NORTH))
        ]


async def complete(sessions: Sessions, msg: Message, result: Result = FAIL) -> None:
    async with sessions.begin() as db:
        owner = await service.claim(db, msg, uuid4())
        if owner:
            await service.finish(db, owner, result)


async def test_concurrent_failures_redelivery_and_alert_cooldown(
    client: AsyncClient, sessions: Sessions
) -> None:
    messages = await batch(client, sessions, 10)
    assert (await client.get(METRICS)).json()["queue_depth"] == 10
    await asyncio.gather(*(complete(sessions, msg) for msg in messages[:8] * 2))
    [incident] = (await client.get(ROOT + "?alerted=true")).json()
    assert incident["occurrence_count"] == incident["revision"] == 8
    url = ROOT + "/" + incident["id"]
    detail = (await client.get(url)).json()
    assert [o["number"] for o in detail["occurrences"] if o["alert"]] == [5]
    assert (await client.get(url + "?limit=3")).json()["next_before"] == 6
    assert (await client.get(url + "?before=6")).json()["occurrences"] == detail[
        "occurrences"
    ][3:]
    executions = (
        await client.get("/api/v1/executions?incident_id=" + incident["id"])
    ).json()
    assert {r["id"] for r in executions} == {str(m.execution_id) for m in messages[:8]}
    async with sessions.begin() as db:
        await db.execute(
            update(Incident).values(last_alert_at=func.now() - timedelta(hours=1))
        )
    await asyncio.gather(*(complete(sessions, msg) for msg in messages[8:]))
    stats = (await client.get(METRICS)).json()
    assert stats["alerts"] == 2 and stats["queue_depth"] == 0
    assert stats["accepted"] == stats["started"] == stats["failed"] == 10
    assert stats["success_rate"] == 0 and stats["execution_latency"]["samples"] == 10
    assert stats["unresolved_incidents"] == 1
    assert (await client.get(METRICS + "?hours=169")).status_code == 422


async def test_policy_window_and_roles(client: AsyncClient, sessions: Sessions) -> None:
    first, second, third = await batch(client, sessions, 3)
    settings = {"window_seconds": 60, "threshold": 2, "cooldown_seconds": 90}
    assert (
        await client.put(POLICY, json=settings, headers=headers("sam"))
    ).status_code == 403
    assert (await client.put(POLICY, json={"threshold": True})).status_code == 422
    assert (await client.put(POLICY, json=settings)).json() == settings
    assert (await client.get(POLICY, headers=headers("alex", "south"))).json()[
        "threshold"
    ] == 5
    await complete(sessions, first)
    async with sessions.begin() as db:
        await db.execute(
            update(Occurrence).values(seen_at=func.now() - timedelta(seconds=65))
        )
    await complete(sessions, second)
    assert (await client.get(ROOT + "?alerted=true")).json() == []
    await complete(sessions, third)
    async with sessions() as db:
        alert = (await db.scalars(select(Alert))).one()
        assert alert.threshold == 2 and alert.number == 3
    with pytest.raises(RuntimeError, match="Archive incident"):
        await asyncio.to_thread(command.downgrade, Config("alembic.ini"), "0013")


async def test_triage_stale_revision_tenant_and_reopen(
    client: AsyncClient, sessions: Sessions
) -> None:
    first, second, third = await batch(client, sessions, 3)
    await complete(sessions, first)
    [incident] = (await client.get(ROOT + "?status=open")).json()
    url = ROOT + "/" + incident["id"]
    operator = headers("sam")
    viewer = headers("alex", "south")
    assert (await client.get(ROOT, headers=viewer)).json() == []
    assert (await client.get(url, headers=viewer)).status_code == 404
    assert (await client.get(METRICS, headers=viewer)).json()["accepted"] == 0
    assert (
        await client.post(url + "/resolve", headers=viewer, json=FIRST)
    ).status_code == 403
    assert (
        await client.post(url + "/resolve", headers=headers("tay", "south"), json=FIRST)
    ).status_code == 404
    competing = await asyncio.gather(
        *(
            client.post(url + "/acknowledge", headers=operator, json=FIRST)
            for _ in range(3)
        )
    )
    assert sorted(response.status_code for response in competing) == [200, 409, 409]
    await complete(sessions, second)
    current = (await client.get(url)).json()
    assert current["status"] == "acknowledged" and current["revision"] == 3
    stale = await client.post(
        url + "/resolve", headers=operator, json={"expected_revision": 2}
    )
    assert stale.status_code == 409
    resolved = await client.post(
        url + "/resolve", headers=operator, json={"expected_revision": 3}
    )
    assert resolved.json()["status"] == "resolved"
    assert (await client.get(METRICS)).json()["unresolved_incidents"] == 0
    async with sessions.begin() as db:
        run = await db.get(Execution, (NORTH, first.execution_id), with_for_update=True)
        assert run and run.finished_at
        await service.terminal(db, run, run.finished_at)
        actions = await db.scalars(
            select(AuditEvent.action).filter_by(
                entity_id=UUID(incident["id"]), actor_id=demo_id("sam")
            )
        )
        assert sorted(actions) == ["incident.acknowledged", "incident.resolved"]
    assert (await client.get(url)).json()["status"] == "resolved"
    await complete(sessions, third)
    reopened = (await client.get(url)).json()
    assert reopened["status"] == "open" and reopened["occurrence_count"] == 3


async def test_terminal_categories_and_rollback(
    client: AsyncClient, sessions: Sessions
) -> None:
    one, two, three, four = await batch(client, sessions, 4)
    with pytest.raises(RuntimeError):
        async with sessions.begin() as db:
            owner = await service.claim(db, one, uuid4())
            assert owner
            await service.finish(db, owner, FAIL)
            raise RuntimeError
    assert (await client.get(ROOT)).json() == []
    await complete(
        sessions, one, Result(Outcome.FAILED, error_code="customer@example.org")
    )
    await complete(sessions, two, Result(Outcome.UNKNOWN, error_code="private"))
    await complete(sessions, three, Result(Outcome.RETRY_SAFE))
    await complete(sessions, four, Result(Outcome.SUCCEEDED))
    data = await client.get(ROOT)
    assert "customer" not in data.text and "private" not in data.text
    assert {i["category"] for i in data.json()} == {"failure", "outcome_unknown"}
    assert all(i["code"] == "other" for i in data.json())
    metrics = (await client.get(METRICS)).json()
    assert metrics["retries"] == 1 and metrics["success_rate"] == pytest.approx(1 / 3)


async def test_retry_exhaustion_opens_incident(
    client: AsyncClient, sessions: Sessions
) -> None:
    msg = await submit(client, sessions, max_attempts=1)
    await complete(sessions, msg, Result(Outcome.RETRY_SAFE))
    [incident] = (await client.get(ROOT)).json()
    assert incident["code"] == "retries_exhausted"
