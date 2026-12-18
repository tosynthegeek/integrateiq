import json
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from pydantic import ValidationError

from integrateiq.connectors import sftp, shipments
from integrateiq.core.config import Settings
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.schemas import Definition, DryRun
from integrateiq.modules.workflows.service import preview

EXAMPLES = Path(__file__).parents[1] / "examples"
ROW = shipments.Shipment(
    order_id="PO-001",
    customer_name='Tọ́sin, "A"',
    erp_reference="erp-42",
    ledger_reference=str(UUID(int=1)),
)


def workflow() -> dict[str, Any]:
    draft = json.loads((EXAMPLES / "order-workflow.json").read_text())["definition"]
    for name in ("accounting", "shipment"):
        draft["steps"].append(json.loads((EXAMPLES / f"{name}-step.json").read_text()))
    return draft


def test_csv_canonical_round_trip() -> None:
    data = (
        "order_id,customer_name,erp_reference,ledger_reference\r\n"
        'PO-001,"Tọ́sin, ""A""",erp-42,00000000-0000-0000-0000-000000000001\r\n'
    ).encode()
    assert ROW.encode() == data and ROW.digest == sha256(data).hexdigest()
    assert shipments.decode(data, ROW) == ROW
    assert ROW.filename == "shipment-PO-001.csv"


@pytest.mark.parametrize(
    "value", ["", "../a", "..", "/a", "a\\b", "a.csv", "id\n", "-2", "=1", "a" * 65]
)
def test_no_paths_in_keys_or_filters(value: str) -> None:
    with pytest.raises(ValidationError):
        shipments.Key(order_id=value)
    with pytest.raises(ValidationError):
        shipments.Filter(prefix=value)


@pytest.mark.parametrize(
    "name", ["", " padded", "a\nb", "a\x00", "=SUM(A1)", "+22", "-5", "@user"]
)
def test_unsafe_csv_text(name: str) -> None:
    with pytest.raises(ValidationError):
        shipments.Shipment.model_validate({**ROW.model_dump(), "customer_name": name})


DATA = ROW.encode()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff",
        b"x" * 4097,
        DATA.replace(b"customer_name", b"name"),
        DATA.replace(b"PO-001", b"other"),
        DATA.replace(b"erp-42,", b""),
        DATA.replace(b"erp-42", b"erp-42,extra"),
        DATA + DATA.splitlines(keepends=True)[1],
        DATA.replace(b"\r\n", b"\n"),
        DATA[:-1],
        DATA.split(b'"', 1)[0] + b'"unterminated',
        DATA.replace(b"erp-42", b"=123"),
    ],
)
def test_reject_malformed_or_mismatched_rows(data: bytes) -> None:
    with pytest.raises(shipments.InvalidShipment):
        shipments.decode(data, ROW)


def test_upload_requires_confirmed_references_and_fixed_path() -> None:
    for field in ("erp_reference", "ledger_reference"):
        draft = workflow()
        draft["steps"][-1]["mapping"]["fields"][field]["from"] = "event.forged"
        with pytest.raises(ValidationError, match="matching ERP"):
            Definition.model_validate(draft)
    draft = workflow()
    draft["steps"][-1]["operation"]["filename_from"] = "event.filename"
    with pytest.raises(ValidationError):
        Definition.model_validate(draft)
    draft = workflow()
    draft["steps"].pop(2)
    with pytest.raises(ValidationError):
        Definition.model_validate(draft)


def test_offline_shipment_preview_binds_to_order() -> None:
    request = DryRun.model_validate_json((EXAMPLES / "order-preview.json").read_text())
    draft = workflow()
    with patch.object(sftp.asyncssh, "connect") as connect:
        result = preview(Definition.model_validate(draft), request)[-1].mapped_input
        assert isinstance(result, shipments.Shipment)
        assert result.customer_name == "A & B" and result.filename == ROW.filename
        assert result.ledger_reference == str(UUID(int=0))
        draft["steps"][-1]["mapping"]["fields"]["customer_name"]["from"] = "event.other"
        request.event["other"] = "Someone else"
        with pytest.raises(MappingError, match="shipment_order_mismatch"):
            preview(Definition.model_validate(draft), request)
        request.fixtures["deliver_shipment"] = ROW
        with pytest.raises(MappingError, match="unexpected_write_fixture"):
            preview(Definition.model_validate(workflow()), request)
        connect.assert_not_called()


def test_restrict_connection_to_provisioned_local_target(tmp_path: Path) -> None:
    config = dict(
        protocol="sftp", name="Partner", target="shipments", secret_ref="logistics"
    )
    for change in (
        {"host": "example.com"},
        {"port": 22},
        {"target": ".."},
        {"secret_ref": "other"},
        {"password": "bad"},
    ):
        with pytest.raises(ValidationError):
            sftp.SftpConfig.model_validate({**config, **change})
    with pytest.raises(ValidationError):
        Settings(app_env="production", local_sftp_keys=tmp_path)
