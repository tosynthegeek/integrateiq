"""Leased comparison pages, schedules and access boundaries on real PostgreSQL."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from partner_helpers import CONFIG, NORTH, database, setup_shipping, submit, tick
from pydantic import SecretStr
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError
from workflow_helpers import (
    CONNECTIONS,
    EXAMPLES,
    FIRST,
    Sessions,
    headers,
    save,
    setup_draft,
)

from integrateiq.connectors import batch, report_source, sftp, shipments, sqlserver
from integrateiq.core.config import Settings
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.executions.repairs import FileRepair
from integrateiq.modules.reconciliation import queue, service
from integrateiq.modules.reconciliation.checks import Page
from integrateiq.modules.reconciliation.compare import Difference
from integrateiq.modules.reconciliation.models import Finding, RuleVersion, Run
from integrateiq.modules.reconciliation.schemas import Definition
from integrateiq.workers import scheduler

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ROOT = "/api/v1/reconciliation"
RULES = ROOT + "/rules"
KEY = {"Idempotency-Key": "check-one"}


@pytest_asyncio.fixture(autouse=True)
async def isolate(sessions: Sessions) -> None:
    async with sessions.begin() as db:
        for table in (Finding, Run, RuleVersion):
            await db.execute(delete(table))


@pytest_asyncio.fixture
async def reports(
    client: AsyncClient, app_settings: Settings, sessions: Sessions
) -> dict[str, Any]:
    database(app_settings)
    app_settings.local_sqlserver_credentials[NORTH] = {"reports": SecretStr("secret")}
    url, _ = await setup_draft(client)
    source = await client.post(CONNECTIONS, json=CONFIG.model_dump())
    target = await client.post(
        CONNECTIONS,
        json=dict(
            protocol="sqlserver",
            target="reporting",
            name="Reports",
            secret_ref="reports",
        ),
    )
    draft = json.loads((EXAMPLES / "report-customers.json").read_text())
    step = draft["definition"]["steps"][0]
    step["connection_id"] = target.json()["id"]
    step["operation"]["source_id"] = source.json()["id"]
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    spec = json.loads((EXAMPLES / "reconcile-reports.json").read_text())
    spec.update(workflow_id=url.split("/")[-1], batch_size=2, interval_seconds=None)
    return spec


async def create(client: AsyncClient, spec: dict[str, Any]) -> str:
    result = await client.post(RULES, json=spec)
    assert result.status_code == 201, result.text
    return RULES + "/" + result.json()["id"]


async def start(client: AsyncClient, rule: str, key: str = "first") -> str:
    result = await client.post(rule + "/runs", headers={"Idempotency-Key": key})
    assert result.status_code == 202, result.text
    return ROOT + "/runs/" + result.json()["id"]


async def test_access_version_pins_and_idempotency(
    client: AsyncClient, reports: dict[str, Any]
) -> None:
    assert (
        await client.post(RULES, json=reports, headers=headers("sam"))
    ).status_code == 403
    assert (
        await client.post(RULES, json=reports, headers=headers("tay", "south"))
    ).status_code == 422
    assert (
        await client.post(RULES, json={**reports, "step_id": "no_step"})
    ).status_code == 422
    rule = await create(client, reports)
    assert (await client.get(rule, headers=headers("tay", "south"))).status_code == 404
    runs = rule + "/runs"
    operator = {**headers("sam"), **KEY}
    replies = await asyncio.gather(
        *(client.post(runs, headers=operator) for _ in range(4))
    )
    assert {r.status_code for r in replies} == {202}
    assert len({r.json()["id"] for r in replies}) == 1
    run = ROOT + "/runs/" + replies[0].json()["id"]
    assert (await client.get(run, headers=headers("tay", "south"))).status_code == 404
    assert (
        await client.post(runs, headers={"Idempotency-Key": "second"})
    ).status_code == 409
    assert (await client.post(runs)).status_code == 422
    update_body = {**reports, "grace_seconds": 1}
    expected = {"Expected-Revision": "1"}
    result = await client.put(rule, json=update_body, headers=expected)
    assert result.json()["revision"] == 2
    assert (await client.put(rule, json=reports, headers=expected)).status_code == 409
    assert (await client.get(rule + "?revision=1")).json()["definition"] == reports
    assert (await client.post(runs, headers=KEY)).json()["revision"] == 1
    assert (await client.get(run)).json()["revision"] == 1
    assert (await client.get(runs)).json()[0]["revision"] == 1


async def test_timer_coalesces_and_does_not_overlap(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    rule = await create(client, {**reports, "interval_seconds": 60})
    rule_id = UUID(rule.split("/")[-1])

    async def due() -> None:
        async with sessions.begin() as db:
            await db.execute(
                update(RuleVersion).filter_by(id=rule_id).values(next_due_at=func.now())
            )

    async def dispatch() -> int:
        async with sessions.begin() as db:
            return await service.dispatch_due(db)

    await due()
    assert sum(await asyncio.gather(*(dispatch() for _ in range(5)))) == 1
    await due()
    await scheduler.run(app_settings, once=True)
    runs = (await client.get(rule + "/runs")).json()
    assert len(runs) == 1 and runs[0]["trigger"] == "schedule"
    assert (await client.get(rule)).json()["next_due_at"] > runs[0]["created_at"]


async def test_stale_lease_cannot_replace_progress(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    url = await start(client, await create(client, reports))
    async with sessions.begin() as db:
        old = await queue.claim(db, app_settings)
        assert old
    async with sessions.begin() as db:
        assert await queue.claim(db, app_settings) is None
        await db.execute(
            update(Run).filter_by(id=old.run_id).values(ready_at=func.now())
        )
    async with sessions.begin() as db:
        new = await queue.claim(db, app_settings)
        assert new and new.token != old.token
    async with sessions.begin() as db:
        assert not await queue.finish(db, old, Page(10, []))
        assert await queue.finish(db, new, Page(1, []))
    assert (await client.get(url)).json()["checked"] == 1


async def test_one_alert_for_a_page_and_no_duplicate_findings(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    reports["batch_size"] = 6
    rule = await create(client, reports)
    await start(client, rule)
    page = Page(
        6, [Difference(str(n), "missing", {"observed_count": 0}) for n in range(6)]
    )
    async with sessions.begin() as db:
        owner = await queue.claim(db, app_settings)
        assert owner
    async with sessions.begin() as db:
        assert await queue.finish(db, owner, page)
    async with sessions.begin() as db:
        assert not await queue.finish(db, owner, page)
    [incident] = (await client.get("/api/v1/incidents?alerted=true")).json()
    assert incident["code"] == "missing" and incident["occurrence_count"] == 6
    url = "/api/v1/incidents/" + incident["id"]
    items = (await client.get(url)).json()["occurrences"]
    assert {row["finding_number"] for row in items} == set(range(1, 7))
    assert sum(row["alert"] is not None for row in items) == 1
    app_settings.ai_backend = "fixture"
    chats = "/api/v1/assistant/conversations"
    chat = (await client.post(chats)).json()
    response = await client.post(
        f"{chats}/{chat['id']}/messages",
        json={
            "expected_revision": 0,
            "question": "Show reconciliation findings",
            "scope": {"run_id": items[0]["run_id"]},
        },
    )
    facts = response.json()["history"][0]["answer"]["facts"]
    assert len(facts) == 6 and all(f["observation"] == "missing" for f in facts)
    assert "observed_count" not in response.text and "record_key" not in response.text


def customer(key: str) -> batch.Customer:
    return batch.Customer(
        partition="north", customer_id=key, updated_at=100, name="Private"
    )


async def test_multipage_findings_and_unavailable_target(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    url = await start(client, await create(client, reports))

    def page(keys: str, more: bool) -> batch.Page:
        return batch.Page([batch.Row((100, k), customer(k)) for k in keys], 100, more)

    with (
        patch.object(
            report_source, "page", side_effect=[page("ab", True), page("c", False)]
        ) as read,
        patch.object(
            sqlserver.Reporting,
            "observe",
            side_effect=[[customer("a"), customer("a")], OSError("private failure")],
        ),
        patch.object(sqlserver.Reporting, "apply") as write,
    ):
        assert await queue.process(sessions, app_settings)
        first = (await client.get(url)).json()
        assert first["status"] == "pending" and first["checked"] == 2
        assert await queue.process(sessions, app_settings)
        window = read.await_args_list[1].args[2]
        assert (
            window.after == (100, "b")
            and window.snapshot == read.await_args_list[0].args[2].snapshot
        )
        write.assert_not_called()
    result = await client.get(url)
    assert "Private" not in result.text and "private failure" not in result.text
    assert "source_digest" not in result.text and "observed_digest" not in result.text
    data = result.json()
    assert (
        data["status"] == "completed" and data["discrepancies"] == data["checked"] == 3
    )
    assert [f["kind"] for f in data["findings"]] == [
        "duplicate",
        "missing",
        "unverifiable",
    ]
    incidents = (await client.get("/api/v1/incidents")).json()
    assert len(incidents) == 3
    for incident in incidents:
        assert incident["category"] == "reconciliation"
        detail = (await client.get("/api/v1/incidents/" + incident["id"])).json()
        [link] = detail["occurrences"]
        assert link["execution_id"] is None and link["run_id"] == data["id"]
        assert data["findings"][link["finding_number"] - 1]["kind"] == incident["code"]
    assert (await client.get("/api/v1/metrics/summary")).json()["discrepancies"] == 3
    assert (await client.get(url + "?limit=2")).json()["next_after"] == 2
    assert (await client.get(url + "?after=2")).json()["findings"] == data["findings"][
        2:
    ]


async def test_source_failure_does_not_report_a_clean_run(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    url = await start(client, await create(client, reports))
    with patch.object(report_source, "page", side_effect=OSError("private")):
        assert await queue.process(sessions, app_settings)
    result = (await client.get(url)).json()
    assert (
        result["status"] == "failed" and result["error_code"] == "source_unverifiable"
    )
    assert result["checked"] == 0


async def test_disabled_connection_blocks_queued_rule(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    rule_url = await create(client, {**reports, "interval_seconds": 60})
    url = await start(client, rule_url)
    async with sessions() as db:
        run = await db.get(Run, (NORTH, UUID(url.split("/")[-1])))
        assert run
        rule = await db.get(RuleVersion, (NORTH, run.rule_id, 1))
        assert rule
        step, _ = await service.resolve(
            db, NORTH, Definition.model_validate(rule.definition), app_settings
        )
    response = await client.patch(
        CONNECTIONS + "/" + str(step.connection_id), json={**FIRST, "enabled": False}
    )
    assert response.status_code == 200
    with patch.object(report_source, "page") as network:
        await queue.process(sessions, app_settings)
        network.assert_not_called()
    assert (await client.get(url)).json()["error_code"] == "connection_unavailable"
    paused = await client.put(
        rule_url, json=reports, headers={"Expected-Revision": "1"}
    )
    assert paused.status_code == 200 and paused.json()["next_due_at"] is None


async def test_repeated_worker_loss_stops_at_bounded_attempts(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    url = await start(client, await create(client, reports))
    for _ in range(3):
        async with sessions.begin() as db:
            owner = await queue.claim(db, app_settings)
            assert owner
        async with sessions.begin() as db:
            await db.execute(
                update(Run).filter_by(id=owner.run_id).values(ready_at=func.now())
            )
    assert not await queue.process(sessions, app_settings)
    assert (await client.get(url)).json()["error_code"] == "lease_exhausted"


async def test_downgrade_guard(client: AsyncClient, reports: dict[str, Any]) -> None:
    await create(client, reports)
    with pytest.raises(DBAPIError, match="Cannot discard reconciliation"):
        await asyncio.to_thread(command.downgrade, Config("alembic.ini"), "0012")


@pytest.mark.skipif(os.getenv("TEST_IMPORTS") != "1", reason="requires order partners")
async def test_confirmed_delivery_drift(
    client: AsyncClient, sessions: Sessions, partner: sftp.Logistics, tmp_path: Path
) -> None:
    settings = partner.settings
    url, draft = await setup_shipping(client, settings)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    event = json.loads((EXAMPLES / "order-preview.json").read_text())["event"]
    event["order_id"] = uuid4().hex
    for _ in range(2):
        run = await submit(client, url, event)
        await tick(sessions, settings, 4)
        assert (await client.get(run)).json()["status"] == "succeeded"
    spec = json.loads((EXAMPLES / "reconcile-shipments.json").read_text())
    spec.update(workflow_id=url.split("/")[-1])
    deferred = await start(client, await create(client, spec))
    assert await queue.process(sessions, settings)
    assert (await client.get(deferred)).json()["checked"] == 0
    spec.update(grace_seconds=0)
    rule = await create(client, spec)
    path = tmp_path / "partner" / f"shipment-{event['order_id']}.csv"
    original = path.read_bytes()
    with patch.object(sftp.Logistics, "upload") as write:
        for expected in ("clean", "mismatch", "missing", "unverifiable"):
            if expected == "mismatch":
                path.write_bytes(original.replace(b"A & B", b"C & D"))
            if expected == "missing":
                path.unlink()
            if expected == "unverifiable":
                path.write_bytes(b"x" * 4097)
            check = await start(client, rule, expected)
            assert await queue.process(sessions, settings)
            data = (await client.get(check)).json()
            assert data["status"] == "completed" and data["checked"] == 1, data
            assert [f["kind"] for f in data["findings"]] == (
                [] if expected == "clean" else [expected]
            ), data
            if expected == "missing":
                assert not path.exists()
        write.assert_not_called()

    proposals = "/api/v1/proposals"

    async def proposal(kind: str) -> dict[str, Any]:
        incidents = (await client.get("/api/v1/incidents")).json()
        item = next(row for row in incidents if row["code"] == kind)
        return {
            "incident_id": item["id"],
            "occurrence": item["occurrence_count"],
            "expected_revision": item["revision"],
        }

    for kind in ("mismatch", "missing", "unverifiable"):
        # Even an otherwise repairable observation expires on a newer scan.
        assert (
            await client.post(proposals, json=await proposal(kind))
        ).status_code == 409
    path.unlink()
    await start(client, rule, "restore")
    assert await queue.process(sessions, settings)
    body = await proposal("missing")
    result = await client.post(proposals, json=body, headers=headers("sam"))
    assert result.status_code == 201, result.text
    route = proposals + "/" + result.json()["id"]
    assert (await client.post(route + "/approve", json=FIRST)).status_code == 200
    assert not path.exists()
    accepted = await client.post(route + "/apply", json={"expected_revision": 2})
    assert accepted.status_code == 202, accepted.text
    assert not path.exists()
    upload = sftp.Logistics.upload

    async def drop_reply(target: sftp.Logistics, record: shipments.Shipment) -> None:
        await upload(target, record)
        raise OSError("lost reply")

    with patch.object(sftp.Logistics, "upload", drop_reply):
        await tick(sessions, settings, 1)
    history = "/api/v1/executions/" + accepted.json()["execution_id"]
    detail = (await client.get(history)).json()
    assert detail["status"] == "succeeded" and detail["trigger"] == "repair", detail
    assert len(detail["steps"]) == 1 and path.read_bytes() == original
    assert (
        await client.get(history + "/replay-preview?mode=replay&target_version=1")
    ).status_code == 409
    verified = await start(client, rule, "verify-restore")
    assert await queue.process(sessions, settings)
    assert (await client.get(verified)).json()["discrepancies"] == 0
    file = shipments.decode(original, shipments.Key(order_id=event["order_id"]))
    path.unlink()
    assert not await FileRepair(partner, file).restore(2)
    assert not path.exists()


async def test_repair_revision_audit_and_source_drift(
    client: AsyncClient,
    reports: dict[str, Any],
    sessions: Sessions,
    app_settings: Settings,
) -> None:
    rule = await create(client, reports)
    await start(client, rule)
    row = customer("a")
    async with sessions.begin() as db:
        owner = await queue.claim(db, app_settings)
        assert owner
    async with sessions.begin() as db:
        change = Difference(
            "a", "missing", {"source_digest": row.digest, "expected_at": 100}
        )
        assert await queue.finish(db, owner, Page(1, [change]))
    [incident] = (await client.get("/api/v1/incidents")).json()
    root = "/api/v1/proposals"
    body = {"incident_id": incident["id"], "occurrence": 1, **FIRST}
    assert (
        await client.post(root, json=body, headers=headers("alex", "south"))
    ).status_code == 403
    assert (
        await client.post(root, json=body, headers=headers("tay", "south"))
    ).status_code == 404
    created = await client.post(root, json=body, headers=headers("sam"))
    assert created.status_code == 201
    path = root + "/" + created.json()["id"]
    assert (await client.post(path + "/approve", json=FIRST)).status_code == 200
    assert (
        await client.post(
            "/api/v1/incidents/" + incident["id"] + "/acknowledge", json=FIRST
        )
    ).status_code == 200
    second = {"expected_revision": 2}
    assert (await client.post(path + "/apply", json=second)).status_code == 409
    created = await client.post(root, json={**body, **second}, headers=headers("sam"))
    path = root + "/" + created.json()["id"]
    assert (await client.post(path + "/approve", json=FIRST)).status_code == 200
    applied = await client.post(path + "/apply", json=second)
    assert applied.status_code == 202, applied.text
    listing = await client.get(
        root, params={"incident_id": incident["id"], "occurrence": 1}
    )
    assert [p["revision"] for p in listing.json()] == [3, 2]
    async with sessions() as db:
        actions = await db.scalars(
            select(AuditEvent.action).filter_by(
                organization_id=NORTH, entity_id=UUID(created.json()["id"])
            )
        )
        assert sorted(actions) == [
            "proposal.applied",
            "proposal.approved",
            "proposal.requested",
        ]
    with (
        patch.object(
            report_source,
            "lookup",
            return_value=row.model_copy(update={"name": "Drift"}),
        ),
        patch.object(sqlserver.Reporting, "repair") as write,
    ):
        await tick(sessions, app_settings, 1)
        write.assert_not_called()
    execution = await client.get("/api/v1/executions/" + applied.json()["execution_id"])
    assert execution.json()["failure_code"] == "repair_rejected"
