"""Real REST and SFTP pages into a separate PostgreSQL database."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from partner_helpers import CONFIG, NORTH, database, register_logistics, submit, tick
from sqlalchemy import func, select, update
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

from integrateiq.connectors import (
    batch,
    customers,
    http,
    imports,
    postgres,
    report_source,
    sftp,
    shipments,
)
from integrateiq.core.config import Settings
from integrateiq.modules.executions import checkpoints, service
from integrateiq.modules.executions.models import Execution

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("TEST_IMPORTS") != "1",
        reason="requires the local customer feed and accounting schema",
    ),
]


def feed(settings: Settings, tenant: UUID = NORTH) -> customers.Customers:
    return customers.Customers(
        http.HttpConfig(name="Customers", base_url="http://127.0.0.1:18080"),
        tenant,
        settings,
    )


def customer(
    partition: str, key: str, stamp: int, name: str = "Anna"
) -> batch.Customer:
    return batch.Customer(
        partition=partition, customer_id=key, updated_at=stamp, name=name
    )


async def workflow(client: AsyncClient, settings: Settings, example: str) -> str:
    url, initial = await setup_draft(client)
    rest = initial["definition"]["steps"][0]["connection_id"]
    draft = json.loads((EXAMPLES / (example + ".json")).read_text())
    step = draft["definition"]["steps"][0]
    if example == "customer-put":
        step["connection_id"] = rest
    else:
        database(settings)
        target = await client.post(CONNECTIONS, json=CONFIG.model_dump())
        assert target.status_code == 201, target.text
        step["connection_id"] = target.json()["id"]
        source = (
            await register_logistics(client) if example == "import-shipments" else rest
        )
        step["operation"].update(source_id=source, page_size=2, overlap_seconds=10)
    await save(client, url, draft)
    result = await client.post(url + "/publish", json=FIRST)
    assert result.status_code == 200, result.text
    return url


async def run_page(
    client: AsyncClient,
    sessions: Sessions,
    settings: Settings,
    url: str,
    partition: str,
) -> str:
    run = await submit(client, url, {"partition": partition})
    await tick(sessions, settings)
    response = await client.get(run)
    assert response.json()["status"] == "succeeded", response.text
    assert response.json()["steps"][0]["attempts"][0]["kind"] == "batch"
    assert partition not in response.text
    return run


async def stored(db: postgres.Accounting, partition: str) -> dict[str, tuple[int, str]]:
    async with db.transaction(write=False) as conn:
        rows = await conn.fetch(
            """SELECT customer_id,updated_at,name FROM accounting.customers
            WHERE partition=$1""",
            partition,
        )
    return {key: (stamp, name) for key, stamp, name in rows}


async def state(sessions: Sessions, partition: str) -> checkpoints.Checkpoint | None:
    async with sessions() as db:
        return await db.scalar(
            select(checkpoints.Checkpoint).filter_by(partition=partition)
        )


async def test_customer_put_proof_and_duplicate(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url = await workflow(client, app_settings, "customer-put")
    row = customer(uuid4().hex, "test", 100)
    original = customers.Customers.put

    async def lose_reply(
        partner: customers.Customers, value: batch.Customer, key: UUID, trace: UUID
    ) -> batch.Customer:
        await original(partner, value, key, trace)
        raise OSError

    with patch.object(customers.Customers, "put", lose_reply):
        run = await submit(client, url, row.model_dump())
        await tick(sessions, app_settings, 2)
        history = (await client.get(run)).json()
        assert history["status"] == "succeeded", history
        assert [a["kind"] for a in history["steps"][0]["attempts"]] == [
            "write",
            "verify",
        ]
        duplicate = await submit(client, url, row.model_dump())
        await tick(sessions, app_settings)
        assert (await client.get(duplicate)).json()["steps"][0]["attempts"][0][
            "kind"
        ] == "reuse"
    with pytest.raises(customers.Refused):
        await feed(app_settings).put(
            row.model_copy(update={"name": "Other"}), uuid4(), uuid4()
        )
    assert await feed(app_settings).lookup(row, uuid4()) == row
    with pytest.raises(customers.Refused):
        await feed(app_settings, uuid4()).lookup(row, uuid4())


async def test_tied_cursor_snapshot_and_late_changes(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url = await workflow(client, app_settings, "sync-customers")
    source = feed(app_settings)
    db = database(app_settings)
    part = uuid4().hex
    for key in "cab":
        await source.put(customer(part, key, 100), uuid4(), uuid4())
    with patch.object(customers.Customers, "page") as network:
        preview = await client.post(
            url + "/dry-run",
            json={**FIRST, "event": {"partition": part}, "fixtures": {}},
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()[0]["mapped_input"] == {"partition": part}
        network.assert_not_called()
    await run_page(client, sessions, app_settings, url, part)
    assert set(await stored(db, part)) == {"a", "b"}
    cursor = await state(sessions, part)
    assert cursor and cursor.after_key == "b" and cursor.snapshot
    status = url + "/checkpoints/sync_customers?source=sync_customers&partition=" + part
    assert (await client.get(status)).json()["has_more"] is True
    assert (
        await client.get(status, headers=headers("tay", "south"))
    ).status_code == 404
    await source.put(customer(part, "d", 95), uuid4(), uuid4())
    await source.put(customer(part, "a", 120, "Later"), uuid4(), uuid4())
    await run_page(client, sessions, app_settings, url, part)
    assert set(await stored(db, part)) == {"a", "b", "c"}
    for _ in range(3):
        await run_page(client, sessions, app_settings, url, part)
    records = await stored(db, part)
    assert set(records) == set("abcd")
    assert records["a"] == (120, "Later") and records["d"] == (95, "Anna")
    assert await stored(database(app_settings, uuid4()), part) == {}
    assert (await client.get(status)).json()["has_more"] is False
    cursor = await state(sessions, part)
    assert (
        cursor
        and cursor.watermark == 120
        and cursor.revision == 5
        and cursor.snapshot is None
    )


async def test_disabled_source_blocks_published_import(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url = await workflow(client, app_settings, "sync-customers")
    definition = (await client.get(url + "/versions/1")).json()["definition"]
    source = definition["steps"][0]["operation"]["source_id"]
    part = uuid4().hex
    run = await submit(client, url, {"partition": part})
    disabled = await client.patch(
        CONNECTIONS + "/" + source, json={**FIRST, "enabled": False}
    )
    assert disabled.status_code == 200
    assert (await client.post(url + "/validate", json=FIRST)).status_code == 422
    with patch.object(customers.Customers, "page") as network:
        await tick(sessions, app_settings)
        network.assert_not_called()
    assert (await client.get(run)).json()["failure_code"] == "connection_unavailable"
    assert await state(sessions, part) is None


async def test_missing_source_key_stops_page_before_target_write(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url = await workflow(client, app_settings, "sync-customers")
    part = uuid4().hex
    row = customer(part, "a", 100)
    response = {
        "snapshot": 2,
        "more": False,
        "rows": [
            {"customer_id": "a", "updated_at": 100, "data": row.model_dump()},
            {"updated_at": 101, "data": {}},
        ],
    }
    with patch.object(customers.Customers, "_call", return_value=response):
        run = await submit(client, url, {"partition": part})
        await tick(sessions, app_settings)
    assert (await client.get(run)).json()["failure_code"] == "invalid_import_page"
    assert await stored(database(app_settings), part) == {}
    assert await state(sessions, part) is None
    assert (await client.get(url + "/quarantine")).json() == []


async def test_worker_loss_after_target_commit(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url = await workflow(client, app_settings, "sync-customers")
    part = uuid4().hex
    await feed(app_settings).put(customer(part, "a", 100), uuid4(), uuid4())
    run = await submit(client, url, {"partition": part})
    original = service.finish

    class Crash(Exception):
        pass

    async def interrupted(*args: Any) -> None:
        await original(*args)
        raise Crash

    with patch.object(service, "finish", interrupted), pytest.raises(Crash):
        await tick(sessions, app_settings)
    db = database(app_settings)
    assert await stored(db, part) == {"a": (100, "Anna")}
    assert await state(sessions, part) is None
    async with sessions.begin() as session:
        await session.execute(
            update(Execution)
            .where(Execution.id == UUID(run.split("/")[-1]))
            .values(lease_expires_at=func.now())
        )
    await tick(sessions, app_settings)
    history = (await client.get(run)).json()
    assert history["status"] == "succeeded", history
    assert [a["status"] for a in history["steps"][0]["attempts"]] == [
        "interrupted",
        "succeeded",
    ]
    assert await stored(db, part) == {"a": (100, "Anna")}
    cursor = await state(sessions, part)
    assert cursor and cursor.revision == 1 and cursor.watermark == 100


async def test_shipment_ties_and_late_arrival_at_overlap_boundary(
    client: AsyncClient, sessions: Sessions, partner: sftp.Logistics, tmp_path: Path
) -> None:
    settings = partner.settings
    url = await workflow(client, settings, "import-shipments")
    part = uuid4().hex

    async def upload(key: str, stamp: int) -> None:
        row = shipments.Shipment(
            order_id=part + key,
            customer_name="Ann",
            erp_reference="erp",
            ledger_reference=str(uuid4()),
        )
        await partner.upload(row)
        os.utime(tmp_path / "partner" / row.filename, (stamp, stamp))

    for key in "cab":
        await upload(key, 200)
    await run_page(client, sessions, settings, url, part)
    cursor = await state(sessions, part)
    assert cursor and cursor.after_key == part + "b" and cursor.snapshot == 200
    await upload("d", 190)
    await run_page(client, sessions, settings, url, part)
    cursor = await state(sessions, part)
    assert cursor and cursor.snapshot is None and cursor.watermark == 200
    await run_page(client, sessions, settings, url, part)
    async with database(settings).transaction(write=False) as conn:
        rows = await conn.fetch(
            "SELECT order_id FROM accounting.shipments WHERE order_id LIKE $1",
            part + "%",
        )
    assert {row[0] for row in rows} == {part + key for key in "abcd"}


async def test_shipment_quarantine_and_conflicting_target(
    client: AsyncClient, sessions: Sessions, partner: sftp.Logistics, tmp_path: Path
) -> None:
    settings = partner.settings
    url = await workflow(client, settings, "import-shipments")
    part = uuid4().hex
    root = tmp_path / "partner"
    row = shipments.Shipment(
        order_id=part + "a",
        customer_name="Ann",
        erp_reference="erp",
        ledger_reference=str(uuid4()),
    )
    await partner.upload(row)
    bad = shipments.Key(order_id=part + "b")
    (root / bad.filename).write_bytes(b"private-invalid-data")
    for path in root.iterdir():
        os.utime(path, (200, 200))
    for _ in range(2):
        await run_page(client, sessions, settings, url, part)
    response = await client.get(url + "/quarantine")
    assert response.status_code == 200 and "private-invalid-data" not in response.text
    assert [(e["source_key"], e["reason"]) for e in response.json()] == [
        (bad.order_id, "invalid_shipment")
    ]
    assert (
        await client.get(url + "/quarantine", headers=headers("tay", "south"))
    ).status_code == 404
    db = database(settings)
    async with db.transaction(write=False) as conn:
        assert (
            await conn.fetchval(
                "SELECT customer_name FROM accounting.shipments WHERE order_id=$1",
                row.order_id,
            )
            == "Ann"
        )
    (root / row.filename).write_bytes(
        row.model_copy(update={"customer_name": "Changed"}).encode()
    )
    run = await submit(client, url, {"partition": part})
    await tick(sessions, settings)
    assert (await client.get(run)).json()["failure_code"] == "import_rejected"
    cursor = await state(sessions, part)
    assert cursor and cursor.revision == 2


async def test_checkpoint_compare_and_swap(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url = await workflow(client, app_settings, "sync-customers")
    workflow_id = UUID(url.split("/")[-1])
    part = uuid4().hex
    cursor = checkpoints.Cursor("sync_customers", part)
    first = checkpoints.Advance(
        cursor, batch.Page([batch.Row((100, "a"), None)], 1, False)
    )
    stale = checkpoints.Advance(
        cursor, batch.Page([batch.Row((200, "b"), None)], 2, False)
    )
    async with sessions.begin() as db:
        assert await first.save(db, NORTH, workflow_id, "sync_customers")
    async with sessions.begin() as db:
        assert not await stale.save(db, NORTH, workflow_id, "sync_customers")
    saved = await state(sessions, part)
    assert saved and saved.watermark == 100 and saved.revision == 1
    assert len((await client.get(url + "/quarantine")).json()) == 1


async def test_report_source_handles_rows_updated_between_pages(
    app_settings: Settings,
) -> None:
    source = database(app_settings)
    part = batch.Partition(partition=uuid4().hex)
    first, last = [customer(part.partition, key, 100) for key in ("A", "a")]
    await imports.apply(
        source,
        batch.Page(
            [batch.Row((100, "A"), first), batch.Row((100, "a"), last)], 100, False
        ),
    )
    page = await report_source.page(source, part, batch.Window((0, ""), None, 1))
    assert page.more and page.rows[0].value == first and page.snapshot == 100
    changed = customer(part.partition, "a", 200)
    await imports.apply(
        source, batch.Page([batch.Row((200, "a"), changed)], 200, False)
    )
    rest = await report_source.page(
        source, part, batch.Window(page.rows[0].position, page.snapshot, 1)
    )
    assert not rest.rows and not rest.more
    fresh = await report_source.page(source, part, batch.Window((100, ""), None, 2))
    assert [r.value for r in fresh.rows] == [first, changed]
    other = await report_source.page(
        database(app_settings, uuid4()), part, batch.Window((0, ""), None, 2)
    )
    assert not other.rows


async def test_downgrade_protects_imports(
    client: AsyncClient, app_settings: Settings
) -> None:
    await workflow(client, app_settings, "customer-put")
    with pytest.raises(DBAPIError, match="Cannot discard import history"):
        await asyncio.to_thread(command.downgrade, Config("alembic.ini"), "0011")
