"""Exercise the scheduler on PostgreSQL with a controllable database clock."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from partner_helpers import NORTH, tick
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError
from workflow_helpers import (
    EXAMPLES,
    FIRST,
    ROOT,
    Sessions,
    fixture,
    headers,
    save,
    setup_draft,
)

from integrateiq.core.config import Settings
from integrateiq.modules.executions.models import Execution, Outbox, TriggerEvent
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.triggers import scheduling
from integrateiq.modules.triggers.models import Schedule
from integrateiq.modules.workflows.models import Workflow
from integrateiq.workers import scheduler

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
START = datetime(2028, 2, 28, 23, 59, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
DUE = START + MINUTE


@pytest_asyncio.fixture(autouse=True)
async def isolate_timers(sessions: Sessions) -> None:
    # The shared queue fixture removes executions but retains trigger receipts.
    async with sessions.begin() as db:
        await db.execute(delete(Schedule))
        await db.execute(delete(TriggerEvent))


def spec() -> dict[str, Any]:
    return json.loads((EXAMPLES / "payment-schedule.json").read_text())


async def publish(
    client: AsyncClient, url: str, draft: dict[str, Any], at: datetime = START
) -> None:
    await save(client, url, draft)
    draft["expected_revision"] += 1
    with patch.object(scheduling, "database_time", return_value=at):
        result = await client.post(
            url + "/publish", json={"expected_revision": draft["expected_revision"]}
        )
        assert result.status_code == 200, result.text


async def setup(client: AsyncClient, **changes: Any) -> tuple[str, dict[str, Any]]:
    url, draft = await setup_draft(client)
    draft["definition"]["trigger"] = {**spec(), **changes}
    await publish(client, url, draft)
    return url, draft


async def dispatch(
    sessions: Sessions, settings: Settings, at: datetime, *, concurrent: int = 1
) -> int:
    async def run() -> int:
        async with sessions.begin() as db:
            return await scheduling.dispatch_due(db, settings)

    with patch.object(scheduling, "database_time", return_value=at):
        return sum(await asyncio.gather(*(run() for _ in range(concurrent))))


async def count(sessions: Sessions) -> int:
    async with sessions() as db:
        totals = [
            await db.scalar(select(func.count()).select_from(table))
            for table in (TriggerEvent, Execution, Outbox)
        ]
        assert totals[0] == totals[1] == totals[2]
        return int(totals[0] or 0)


async def test_concurrent_ticks_and_duplicate_occurrence(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, _ = await setup(client, overlap_policy="allow")
    assert await dispatch(sessions, app_settings, DUE - timedelta(microseconds=1)) == 0
    assert await dispatch(sessions, app_settings, DUE, concurrent=8) == 1
    assert await count(sessions) == 1
    async with sessions.begin() as db:
        receipt = (await db.scalars(select(TriggerEvent))).one()
        assert receipt.kind == "schedule" and receipt.actor_id is None
        assert receipt.trigger_id == UUID(url.split("/")[-1])
        assert receipt.event_key == "2028-02-29T00:00:00.000000Z"
        assert (
            receipt.input_bytes
            and json.loads(receipt.input_bytes) == fixture()["event"]
        )
        first = (await db.scalars(select(Execution))).one()
        assert first.workflow_version == 1
        await db.execute(update(Schedule).values(next_due_at=DUE))
    # Even a repeated claim of the same logical instant hits the receipt constraint.
    assert await dispatch(sessions, app_settings, DUE) == 1
    assert await count(sessions) == 1
    assert await dispatch(sessions, app_settings, DUE + MINUTE) == 1
    assert await count(sessions) == 2


async def test_rollback_and_locked_timer_are_safe(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, _ = await setup(client)
    with patch.object(scheduling, "database_time", return_value=DUE):
        async with sessions() as db:
            assert await scheduling.dispatch_due(db, app_settings) == 1
            async with sessions.begin() as other:
                async with asyncio.timeout(3):
                    assert await scheduling.dispatch_due(other, app_settings) == 0
            await db.rollback()
    assert await count(sessions) == 0
    assert (await client.get(url + "/schedule")).json()["last_decision"] is None
    assert await dispatch(sessions, app_settings, DUE) == 1
    assert await count(sessions) == 1


async def test_publishing_one_workflow_does_not_block_another(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    first, _ = await setup(client)
    second, _ = await setup(client)
    async with sessions.begin() as publisher:
        await publisher.get(
            Workflow, (NORTH, UUID(first.split("/")[-1])), with_for_update=True
        )
        async with asyncio.timeout(3):
            assert await dispatch(sessions, app_settings, DUE) == 1
        assert (await client.get(first + "/schedule")).json()["last_decision"] is None
        assert (await client.get(second + "/schedule")).json()[
            "last_decision"
        ] == "dispatched"
    assert await dispatch(sessions, app_settings, DUE) == 1
    assert await count(sessions) == 2


async def test_scheduler_reports_failed_tick_and_retries_after_rollback(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    await setup(client)
    with (
        patch.object(scheduling, "database_time", return_value=DUE),
        patch.object(scheduling.service, "accept", side_effect=OSError),
        pytest.raises(SystemExit) as stopped,
    ):
        await scheduler.run(app_settings, once=True)
    assert stopped.value.code == 1
    assert await count(sessions) == 0
    assert await dispatch(sessions, app_settings, DUE) == 1


@pytest.mark.parametrize("policy", ["skip", "latest"])
async def test_missed_cron_occurrences(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, policy: str
) -> None:
    url, _ = await setup(
        client, interval_seconds=None, cron="*/15 * * * *", missed_run_policy=policy
    )
    assert await dispatch(sessions, app_settings, DUE + 47 * MINUTE) == 1
    state = (await client.get(url + "/schedule")).json()
    assert state["next_due_at"] == "2028-02-29T01:00:00Z"
    assert state["last_due_at"] == "2028-02-29T00:45:00Z"
    assert state["last_decision"] == ("missed" if policy == "skip" else "coalesced")
    assert await count(sessions) == int(policy == "latest")
    if policy == "latest":
        async with sessions() as db:
            assert (
                await db.scalar(select(TriggerEvent.event_key))
                == "2028-02-29T00:45:00.000000Z"
            )
    else:
        assert await dispatch(sessions, app_settings, DUE + 61 * MINUTE) == 1
        assert await count(sessions) == 1


@pytest.mark.parametrize(
    "status", ["pending", "running", "retry_wait", "outcome_unknown"]
)
async def test_unfinished_run_skips_overlap(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, status: str
) -> None:
    url, _ = await setup(client)
    assert await dispatch(sessions, app_settings, DUE) == 1
    async with sessions.begin() as db:
        run = (await db.scalars(select(Execution))).one()
        run.status = status
        if status == "running":
            run.lease_owner = uuid4()
            run.lease_expires_at = DUE + 3 * MINUTE
            run.deadline_at = DUE + 5 * MINUTE
        if status == "retry_wait":
            run.next_attempt_at = DUE + 3 * MINUTE
    assert await dispatch(sessions, app_settings, DUE + MINUTE) == 1
    assert await count(sessions) == 1
    state = (await client.get(url + "/schedule")).json()
    assert state["last_decision"] == "overlap"
    assert state["next_due_at"] == "2028-02-29T00:02:00Z"
    assert await dispatch(sessions, app_settings, DUE + MINUTE) == 0


async def test_recovery_respects_timer_overlap(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    await setup(client)
    await dispatch(sessions, app_settings, DUE)
    async with sessions() as db:
        run = "/api/v1/executions/" + str(await db.scalar(select(Execution.id)))
    assert (await client.post(run + "/cancel")).status_code == 202
    params = {"mode": "replay", "target_version": 1}
    assert (await client.get(run + "/replay-preview", params=params)).status_code == 200
    await dispatch(sessions, app_settings, DUE + MINUTE)
    assert await count(sessions) == 2
    assert (await client.get(run + "/replay-preview", params=params)).status_code == 409
    body = {
        **params,
        "approved_writes": [],
        "expected_generation": 1,
        "request_id": str(uuid4()),
    }
    assert (await client.post(run + "/replay", json=body)).status_code == 409


async def test_publication_controls_timer_and_pins_version(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup(client)
    status = url + "/schedule"
    first = (await client.get(status)).json()
    assert first["next_due_at"] == "2028-02-29T00:00:00Z"
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    assert (await client.get(status)).json() == first
    trigger = draft["definition"]["trigger"]
    trigger["event"]["payment_id"] = "pay-002"
    await publish(client, url, draft, START + timedelta(seconds=20))
    assert (await client.get(status)).json()["next_due_at"] == first["next_due_at"]
    await dispatch(sessions, app_settings, DUE)
    async with sessions() as db:
        assert await db.scalar(select(Execution.workflow_version)) == 2
        data = await db.scalar(select(TriggerEvent.input_bytes))
        assert data and json.loads(data)["payment_id"] == "pay-002"
    trigger["enabled"] = False
    await publish(client, url, draft, DUE)
    assert (await client.get(status)).json()["next_due_at"] is None
    assert await dispatch(sessions, app_settings, DUE + 90 * MINUTE) == 0
    trigger.update(enabled=True, interval_seconds=120)
    await publish(client, url, draft, DUE + 90 * MINUTE)
    assert (await client.get(status)).json()["next_due_at"] == "2028-02-29T01:32:00Z"
    draft["definition"]["trigger"] = {"type": "manual"}
    await publish(client, url, draft)
    assert (await client.get(status)).status_code == 404
    assert await count(sessions) == 1


async def test_schedule_is_tenant_scoped_and_not_manually_submittable(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, _ = await setup(client)
    status = url + "/schedule"
    assert (
        await client.get(status, headers=headers("tay", "south"))
    ).status_code == 404
    response = await client.get(status, headers=headers("sam"))
    assert response.status_code == 200 and "pay-001" not in response.text
    catalog = (await client.get(ROOT + "/published")).json()
    assert next(w for w in catalog if url.endswith(w["id"]))["trigger"] == "schedule"
    manual = await client.post(
        url + "/executions",
        json=fixture()["event"],
        headers={"Idempotency-Key": "manual"},
    )
    assert manual.status_code == 409
    async with sessions.begin() as db:
        org = await db.get(Organization, NORTH)
        assert org
        org.status = "disabled"
    try:
        assert await dispatch(sessions, app_settings, DUE) == 0
        assert await count(sessions) == 0
    finally:
        async with sessions.begin() as db:
            await db.execute(
                update(Organization)
                .where(Organization.id == NORTH)
                .values(status="active")
            )


async def test_invalid_event_rejected_at_draft(client: AsyncClient) -> None:
    url, draft = await setup_draft(client)
    draft["definition"]["trigger"] = {
        **spec(),
        "event": {"private": "sensitive-demo-input"},
    }
    response = await client.put(url + "/draft", json=draft)
    assert response.status_code == 422 and "sensitive-demo-input" not in response.text
    assert (await client.get(url + "/schedule")).status_code == 404


@pytest.mark.skipif(
    os.getenv("TEST_PAYMENT_SIMULATOR") != "1", reason="requires payment REST"
)
async def test_scheduler_command_to_worker(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, _ = await setup(client)
    # Make the timer due without sleeping. Both commands use the real DB clock.
    async with sessions.begin() as db:
        await db.execute(update(Schedule).values(next_due_at=func.now()))
    await scheduler.run(app_settings, once=True)
    await tick(sessions, app_settings)
    async with sessions() as db:
        run = (await db.scalars(select(Execution))).one()
        history = (await client.get("/api/v1/executions/" + str(run.id))).json()
        assert history["trigger"] == "schedule" and history["status"] == "succeeded", (
            history
        )
        assert history["steps"][0]["step_id"] == "verify_payment"
    timer = (await client.get(url + "/schedule")).json()
    assert timer["last_decision"] == "dispatched"
    assert (
        await dispatch(
            sessions, app_settings, datetime.fromisoformat(timer["next_due_at"])
        )
        == 1
    )
    assert await count(sessions) == 2


async def test_downgrade_protects_timers(client: AsyncClient) -> None:
    await setup(client)
    with pytest.raises(DBAPIError, match="Cannot discard schedules"):
        await asyncio.to_thread(command.downgrade, Config("alembic.ini"), "0010")
