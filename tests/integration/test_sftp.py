"""Exercise a real loopback SFTP server with disposable tenant keys."""

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import AsyncClient
from partner_helpers import NORTH, setup_accounting, submit, tick
from workflow_helpers import (
    CONNECTIONS,
    EXAMPLES,
    FIRST,
    Sessions,
    headers,
    save,
    setup_draft,
)

from integrateiq.connectors import sftp, shipments
from integrateiq.connectors.base import TargetDenied
from integrateiq.connectors.sftp import asyncssh
from integrateiq.core.config import Settings

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
CONFIG = sftp.SftpConfig(
    protocol="sftp", name="Logistics", target="shipments", secret_ref="logistics"
)
ROW = shipments.Shipment(
    order_id="PO-001",
    customer_name="A & B",
    erp_reference="erp-42",
    ledger_reference=str(uuid4()),
)


@pytest_asyncio.fixture
async def partner(
    tmp_path: Path, app_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[sftp.Logistics]:
    root = tmp_path / "partner"
    root.mkdir()
    keys = tmp_path / "keys" / str(NORTH)
    keys.mkdir(parents=True)
    host = asyncssh.generate_private_key("ssh-ed25519")
    host.write_public_key(keys / "host.pub")
    identity = asyncssh.generate_private_key("ssh-ed25519")
    identity.write_private_key(keys / "logistics.key")

    class Server(asyncssh.SSHServer):
        def public_key_auth_supported(self) -> bool:
            return True

        def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
            return username == str(NORTH) and key == identity.convert_to_public()

    async with await asyncssh.listen(
        "127.0.0.1",
        0,
        server_factory=Server,
        server_host_keys=[host],
        sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=bytes(root)),
        config=None,
    ) as listener:
        monkeypatch.setattr(sftp, "LOCAL_PORT", listener.get_port())
        app_settings.sftp_host = "127.0.0.1"
        app_settings.local_sftp_keys = keys.parent
        yield sftp.Logistics(CONFIG, NORTH, app_settings)


async def test_pins_and_tenant_isolation(
    client: AsyncClient, partner: sftp.Logistics, tmp_path: Path
) -> None:
    client.headers.update(headers())
    created = await client.post(CONNECTIONS, json=CONFIG.model_dump())
    assert created.status_code == 201, created.text
    path = CONNECTIONS + "/" + created.json()["id"]
    assert (await client.post(path + "/test")).json()["healthy"]
    assert (await client.get(path, headers=headers("tay", "south"))).status_code == 404
    assert (
        await client.post(
            CONNECTIONS, json=CONFIG.model_dump(), headers=headers("tay", "south")
        )
    ).status_code == 422
    keys = tmp_path / "keys" / str(NORTH)
    pin = keys / "host.pub"
    original = pin.read_bytes()
    wrong = asyncssh.generate_private_key("ssh-ed25519")
    wrong.write_public_key(pin)
    with pytest.raises(TargetDenied):
        await partner.upload(ROW)
    assert (await client.post(path + "/test")).status_code == 422
    pin.write_bytes(original)
    wrong.write_private_key(keys / "logistics.key")
    with pytest.raises(TargetDenied):
        await partner.health_check()
    assert not list((tmp_path / "partner").iterdir())


async def test_delivery_is_immutable_and_bounded(
    partner: sftp.Logistics, tmp_path: Path
) -> None:
    root = tmp_path / "partner"
    path = root / ROW.filename
    assert await partner.download(ROW) is None
    assert await partner.upload(ROW) == ROW
    assert await partner.upload(ROW) == ROW
    with pytest.raises(sftp.Conflict):
        await partner.upload(ROW.model_copy(update={"customer_name": "Other"}))
    assert path.read_bytes() == ROW.encode()
    query = shipments.Filter(prefix="PO")
    (root / ".hidden.part").write_bytes(b"temporary")
    (root / "shipment-other.csv").write_bytes(ROW.encode())
    assert (await partner.list_files(query)).files == [ROW.filename]
    for data in (b"malformed", b"x" * 4097):
        path.write_bytes(data)
        with pytest.raises(shipments.InvalidShipment):
            await partner.download(ROW)
        with pytest.raises(shipments.InvalidShipment):
            await partner.upload(ROW)
        assert path.read_bytes() == data
    path.unlink()
    path.symlink_to("shipment-other.csv")
    with pytest.raises(shipments.InvalidShipment):
        await partner.download(ROW)
    with pytest.raises(shipments.InvalidShipment):
        await partner.list_files(query)
    path.unlink()
    for index in range(101):
        (root / f"shipment-PO-{index}.csv").write_bytes(ROW.encode())
    with pytest.raises(shipments.InvalidShipment):
        await partner.list_files(query)


async def test_partial_staging_failure_never_publishes(
    partner: sftp.Logistics, tmp_path: Path
) -> None:
    original = asyncssh.SFTPClientFile.write

    async def interrupt(remote: Any, data: bytes) -> int:
        await original(remote, data[:20])
        raise OSError("interrupted write")

    with (
        patch.object(asyncssh.SFTPClientFile, "write", interrupt),
        pytest.raises(sftp.NotPublished),
    ):
        await partner.upload(ROW)
    assert not list((tmp_path / "partner").iterdir())
    assert await partner.upload(ROW) == ROW


async def test_different_valid_csv_in_staging_never_published(
    partner: sftp.Logistics, tmp_path: Path
) -> None:
    original = asyncssh.SFTPClientFile.write

    async def change(remote: Any, data: bytes) -> int:
        return await original(remote, data.replace(b"erp-42", b"erp-43"))

    with (
        patch.object(asyncssh.SFTPClientFile, "write", change),
        pytest.raises(shipments.InvalidShipment, match="Temporary file mismatch"),
    ):
        await partner.upload(ROW)
    assert not list((tmp_path / "partner").iterdir())


async def register(client: AsyncClient) -> str:
    created = await client.post(CONNECTIONS, json=CONFIG.model_dump())
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def test_list_and_download_in_preview_and_worker(
    client: AsyncClient, partner: sftp.Logistics, sessions: Sessions
) -> None:
    await partner.upload(ROW)
    url, draft = await setup_draft(client)
    connection = await register(client)
    steps = draft["definition"]["steps"] = []
    for action, field in (("list", "prefix"), ("download", "order_id")):
        steps.append(
            dict(
                id=action,
                connection_id=connection,
                connection_revision=1,
                operation={"type": "sftp_" + action, "format": "csv"},
                mapping={
                    "fields": {field: {"from": "event.order_id", "required": True}}
                },
            )
        )
    await save(client, url, draft)
    event = {"order_id": ROW.order_id}
    fixtures = {"list": {"files": [ROW.filename]}, "download": ROW.model_dump()}
    with patch.object(sftp.asyncssh, "connect") as transport:
        preview = await client.post(
            url + "/dry-run", json={**FIRST, "event": event, "fixtures": fixtures}
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()[1]["mapped_input"] == event
        transport.assert_not_called()
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    for order, status in ((ROW.order_id, "succeeded"), ("absent", "failed")):
        run = await submit(client, url, {"order_id": order})
        await tick(sessions, partner.settings, 2)
        history = await client.get(run)
        assert history.json()["status"] == status, history.text
        if status == "failed":
            assert history.json()["failure_code"] == "shipment_not_found"
        assert ROW.customer_name not in history.text


@pytest.mark.skipif(
    os.getenv("TEST_ACCOUNTING_SIMULATOR") != "1",
    reason="requires payment, ERP and accounting",
)
@pytest.mark.parametrize("changed", [False, True])
async def test_rename_requires_verified_content_before_reuse(
    client: AsyncClient,
    partner: sftp.Logistics,
    sessions: Sessions,
    tmp_path: Path,
    changed: bool,
) -> None:
    settings = partner.settings
    url, draft = await setup_accounting(client, settings)
    step = json.loads((EXAMPLES / "shipment-step.json").read_text())
    step["connection_id"] = await register(client)
    draft["definition"]["steps"].append(step)
    await save(client, url, draft)
    preview = json.loads((EXAMPLES / "order-preview.json").read_text())
    check = await client.post(url + "/dry-run", json=preview)
    assert check.status_code == 200, check.text
    assert check.json()[3]["mapped_input"]["customer_name"] == "A & B"
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    event = {**preview["event"], "order_id": uuid4().hex}
    run = await submit(client, url, event)
    original = asyncssh.SFTPClient.rename
    renamed = []

    async def lose_response(
        remote: asyncssh.SFTPClient, source: str, destination: str
    ) -> None:
        await original(remote, source, destination)
        renamed.append(destination)
        if changed:
            path = tmp_path / "partner" / destination.lstrip("/")
            path.write_bytes(path.read_bytes().replace(b"A & B", b"C & D"))
            return
        raise OSError("lost rename reply")

    with patch.object(asyncssh.SFTPClient, "rename", lose_response):
        await tick(sessions, settings, 5)
        history = await client.get(run)
        if changed:
            assert history.json()["status"] == "outcome_unknown", history.text
            assert history.json()["failure_code"] == "verification_mismatch"
            assert len(renamed) == 1
            return
        assert history.json()["status"] == "succeeded", history.text
        assert event["order_id"] not in history.text and "A & B" not in history.text
        attempts = history.json()["steps"][3]["attempts"]
        assert [(a["kind"], a["status"]) for a in attempts] == [
            ("write", "outcome_unknown"),
            ("verify", "succeeded"),
        ]
        key = shipments.Key(order_id=event["order_id"])
        delivered = await partner.download(key)
        assert delivered and delivered.customer_name == "A & B"
        params = {"mode": "replay", "target_version": 1}
        plan = (await client.get(run + "/replay-preview", params=params)).json()
        assert plan["writes"][-1]["action"] == sftp.UPLOAD
        body = {
            **params,
            "expected_generation": plan["expected_generation"],
            "request_id": str(uuid4()),
            "approved_writes": [
                "create_purchase_order",
                "record_accounting",
                "deliver_shipment",
            ],
        }
        child = await client.post(run + "/replay", json=body)
        assert child.status_code == 202, child.text
        await tick(sessions, settings, 4)
        replay = (await client.get("/api/v1/executions/" + child.json()["id"])).json()
        assert replay["status"] == "succeeded"
        assert replay["steps"][3]["attempts"][0]["kind"] == "reuse"
        assert renamed == ["/" + key.filename]
        assert list((tmp_path / "partner").iterdir()) == [
            tmp_path / "partner" / key.filename
        ]
