"""Live ODBC and workflow tests in the installed Linux image."""

import asyncio
import json
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyodbc
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from integrateiq.connectors import batch, imports, postgres, sqlserver
from integrateiq.core.config import Settings
from integrateiq.main import create_app
from integrateiq.modules.identity.seed import demo_id, seed
from integrateiq.workers import reconciliation
from integrateiq.workers.__main__ import run

NORTH = demo_id("north")
SOURCE = postgres.PostgresConfig(
    name="Accounting", protocol="postgresql", target="accounting", secret_ref="ledger"
)
REPORTS = sqlserver.SqlServerConfig(
    name="Reports", protocol="sqlserver", target="reporting", secret_ref="reports"
)


def customer(
    partition: str, key: str, stamp: int = 100, name: str = "Ana"
) -> batch.Customer:
    return batch.Customer(
        partition=partition, customer_id=key, updated_at=stamp, name=name
    )


def check_permissions(password: SecretStr, part: str) -> None:
    with closing(
        pyodbc.connect(
            "Driver={ODBC Driver 18 for SQL Server};"
            "Server=reporting;Database=reporting;"
            "Encrypt=yes;TrustServerCertificate=yes;UID=report_writer;PWD="
            + password.get_secret_value(),
            timeout=5,
        )
    ) as db:
        cur = db.cursor()
        # Omit the organization predicate to exercise the database policy.
        for tenant, count in [(uuid4(), 0), (NORTH, 50)]:
            cur.execute(
                "EXEC sys.sp_set_session_context N'organization_id', ?", str(tenant)
            )
            cur.execute("SELECT count(*) FROM dbo.customers WHERE partition_id=?", part)
            assert cur.fetchval() == count
        cur.execute("SELECT HAS_PERMS_BY_NAME('dbo.customers', 'OBJECT', 'DELETE')")
        assert cur.fetchval() == 0


async def contract(settings: Settings) -> None:
    target = sqlserver.Reporting(REPORTS, NORTH, settings)
    part = uuid4().hex
    rows = [customer(part, str(i), name="🌍" * 120) for i in range(50)]
    assert await target.lookup(rows[0]) is None
    await target.apply(rows)
    await target.apply(rows)
    assert await target.lookup(rows[-1]) == rows[-1]
    changed = customer(part, "0", 101, "O’Connor")
    await asyncio.gather(*(target.apply([changed]) for _ in range(4)))
    await target.apply(rows)
    assert await target.lookup(rows[0]) == changed
    extra = customer(part, "extra")
    try:
        await target.apply([extra, customer(part, "0", 101, "Conflict")])
    except sqlserver.Refused:
        pass
    else:
        raise AssertionError("Expected an equal-version conflict")
    assert await target.lookup(extra) is None
    assert await target.lookup(changed) == changed
    password = settings.local_sqlserver_credentials[NORTH]["reports"]
    await asyncio.to_thread(check_permissions, password, part)
    print(
        "SQL Server full page, concurrency, Unicode, rollback and tenant policy passed"
    )


async def workflows(client: AsyncClient, settings: Settings) -> None:
    connections = "/api/v1/connections"
    root = "/api/v1/workflows"
    pg = postgres.Accounting(SOURCE, NORTH, settings)
    target = sqlserver.Reporting(REPORTS, NORTH, settings)
    part = uuid4().hex

    async def register(
        config: postgres.PostgresConfig | sqlserver.SqlServerConfig,
    ) -> str:
        created = await client.post(connections, json=config.model_dump())
        assert created.status_code == 201, created.text
        assert (
            settings.local_sqlserver_credentials[NORTH]["reports"].get_secret_value()
            not in created.text
        )
        connection = created.json()["id"]
        probe = await client.post(f"{connections}/{connection}/test")
        assert probe.json()["healthy"], probe.text
        return connection

    source_id = await register(SOURCE)
    target_id = await register(REPORTS)

    async def publish(example: str) -> str:
        draft = json.loads(Path("/examples", example + ".json").read_text())
        step = draft["definition"]["steps"][0]
        step["connection_id"] = target_id
        if example == "report-customers":
            step["operation"].update(
                source_id=source_id, page_size=2, overlap_seconds=10
            )
        created = await client.post(root, json={"name": example})
        url = root + "/" + created.json()["id"]
        saved = await client.put(url + "/draft", json=draft)
        assert saved.status_code == 200, saved.text
        result = await client.post(url + "/publish", json={"expected_revision": 1})
        assert result.status_code == 200, result.text
        return url

    async def execute(
        url: str, event: dict[str, Any], failure: str | None = None
    ) -> None:
        receipt = await client.post(
            url + "/executions", json=event, headers={"Idempotency-Key": uuid4().hex}
        )
        assert receipt.status_code == 202, receipt.text
        await run(settings, once=True)
        history = await client.get(
            "/api/v1/executions/" + receipt.json()["execution_id"]
        )
        assert history.json()["status"] == ("failed" if failure else "succeeded"), (
            history.text
        )
        assert history.json()["failure_code"] == failure, history.text
        assert part not in history.text

    async def store(*rows: batch.Customer) -> None:
        await imports.apply(
            pg,
            batch.Page(
                [batch.Row((r.updated_at, r.customer_id), r) for r in rows], 0, False
            ),
        )

    report = await publish("report-customers")
    lookup = await publish("report-lookup")
    checkpoints = (
        report + "/checkpoints/report_customers?source=report_customers&partition="
    )
    progress = checkpoints + part
    event = {"partition": part}
    key = {**event, "customer_id": "A"}
    await execute(lookup, key, "report_not_found")
    first, second, last = [customer(part, k) for k in ("A", "a", "b")]
    await store(first, second, last)
    await execute(report, event)
    assert (await client.get(progress)).json()["has_more"]
    assert await target.lookup(first) == first and await target.lookup(second) == second
    assert await target.lookup(last) is None
    await execute(report, event)
    assert not (await client.get(progress)).json()["has_more"]
    await execute(lookup, key)
    assert await target.lookup(last) == last
    late, newer = customer(part, "late", 90), customer(part, "A", 110, "New")
    await store(late, newer)
    for _ in range(4):
        await execute(report, event)
    for row in (late, newer, second, last):
        assert await target.lookup(row) == row
    status = (await client.get(progress)).json()
    assert status["watermark"] == 110 and status["revision"] == 6

    # A failed verification must roll back other writes and leave the cursor absent.
    conflict = uuid4().hex
    pending = customer(conflict, "a")
    await store(pending, customer(conflict, "b"))
    await target.apply([customer(conflict, "b", name="Different")])
    await execute(report, {"partition": conflict}, "import_rejected")
    assert (await client.get(checkpoints + conflict)).status_code == 404
    assert await target.lookup(pending) is None

    # Use a new partition and introduce drift before the read-only check.
    drift = uuid4().hex
    missing, late_row, wrong, match = [customer(drift, key) for key in "abcd"]
    await store(missing, late_row, wrong, match)
    stale = customer(drift, "b", 90)
    changed_name = customer(drift, "c", 100, "Private name")
    await target.apply([stale, changed_name, match])
    spec = json.loads(Path("/examples/reconcile-reports.json").read_text())
    spec.update(workflow_id=report.split("/")[-1], batch_size=2)
    spec["comparison"]["partition"] = drift
    root_url = "/api/v1/reconciliation"
    rule = await client.post(root_url + "/rules", json=spec)
    assert rule.status_code == 201, rule.text
    runs = root_url + "/rules/" + rule.json()["id"] + "/runs"
    started = await client.post(runs, headers={"Idempotency-Key": "check-1"})
    assert started.status_code == 202, started.text
    for _ in range(2):
        await reconciliation.run(settings, once=True)
    result = await client.get(root_url + "/runs/" + started.json()["id"])
    check = result.json()
    assert check["status"] == "completed" and check["checked"] == 4, check
    assert [(row["record_key"], row["kind"]) for row in check["findings"]] == [
        ("a", "missing"),
        ("b", "late"),
        ("c", "mismatch"),
    ], check
    assert "Private name" not in result.text
    assert await target.lookup(missing) is None
    assert await target.lookup(wrong) == changed_name
    assert await target.lookup(late_row) == stale
    assert (await client.get(checkpoints + drift)).status_code == 404
    print("Two-page read-only PostgreSQL and SQL Server reconciliation passed")

    proposals = "/api/v1/proposals"
    incidents = (await client.get("/api/v1/incidents")).json()
    for finding, expected, old in zip(
        check["findings"],
        [missing, late_row, wrong],
        [None, stale, changed_name],
        strict=True,
    ):
        incident = next(
            r
            for r in incidents
            if r["category"] == "reconciliation" and r["code"] == finding["kind"]
        )
        request = await client.post(
            proposals,
            json={
                "incident_id": incident["id"],
                "occurrence": 1,
                "expected_revision": incident["revision"],
            },
        )
        assert request.status_code == 201, request.text
        path = proposals + "/" + request.json()["id"]
        approved = await client.post(path + "/approve", json={"expected_revision": 1})
        assert approved.status_code == 200, approved.text
        applied = await client.post(path + "/apply", json={"expected_revision": 2})
        assert applied.status_code == 202, applied.text
        assert await target.lookup(expected) == old
        await run(settings, once=True)
        execution = await client.get(
            "/api/v1/executions/" + applied.json()["execution_id"]
        )
        assert execution.json()["status"] == "succeeded", execution.text
        assert await target.lookup(expected) == expected
        await target.repair(expected, None if old is None else old.digest)
    assert (await client.get(checkpoints + drift)).status_code == 404
    # An approved repair must not replace a changed target or a newer version.
    for replacement, digest in [(changed_name, stale.digest), (stale, late_row.digest)]:
        try:
            await target.repair(replacement, digest)
        except sqlserver.Refused:
            pass
        else:
            raise AssertionError("Stale repair was accepted")
    assert (
        await target.lookup(wrong) == wrong
        and await target.lookup(late_row) == late_row
    )
    print("Approved single-row repairs, redelivery and drift protection passed")

    disabled = await client.patch(
        connections + "/" + target_id, json={"expected_revision": 1, "enabled": False}
    )
    assert disabled.status_code == 200
    await execute(report, event, "connection_unavailable")
    await execute(lookup, key, "connection_unavailable")
    assert (await client.get(progress)).json() == status
    print(
        "Reporting publication, pagination, repeated scans, lookup and disable passed"
    )


async def main() -> None:
    settings = Settings(
        app_env="test",
        auth_backend="local_dev",
        local_auth_tokens={"alex": SecretStr("test-admin")},
    )
    assert "/report_test_" in settings.database_url.get_secret_value()
    await contract(settings)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with app.state.sessions.begin() as db:
            await seed(db)
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://local",
            headers={
                "Authorization": "Bearer test-admin",
                "X-Organization-ID": str(NORTH),
            },
        ) as client:
            await workflows(client, settings)


if __name__ == "__main__":
    asyncio.run(main())
