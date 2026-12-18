import json
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from integrateiq.connectors import batch, sqlserver
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.schemas import Definition, DryRun
from integrateiq.modules.workflows.service import preview

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
CONFIG = dict(
    protocol="sqlserver", name="Reports", target="reporting", secret_ref="reports"
)


def definition(name: str) -> dict[str, Any]:
    return json.loads((EXAMPLES / (name + ".json")).read_text())["definition"]


@pytest.mark.parametrize(
    "override",
    [
        {"target": "master"},
        {"host": "elsewhere"},
        {"driver": "unknown"},
        {"password": "raw"},
        {"timeout_seconds": 0},
        {"timeout_seconds": 11},
    ],
)
def test_only_approved_reporting_server(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        sqlserver.SqlServerConfig.model_validate({**CONFIG, **override})


def test_reporting_secret_scope() -> None:
    tenant = uuid4()
    credentials = {tenant: {"reports": SecretStr("synthetic")}}
    settings = Settings(app_env="test", local_sqlserver_credentials=credentials)
    config = sqlserver.SqlServerConfig.model_validate(CONFIG)
    assert (
        sqlserver.validate_target(config, tenant, settings)
        == credentials[tenant]["reports"]
    )
    with pytest.raises(TargetDenied):
        sqlserver.validate_target(config, uuid4(), settings)
    with pytest.raises(ValidationError, match="Local SQL Server"):
        Settings(app_env="production", local_sqlserver_credentials=credentials)


@pytest.mark.parametrize(
    "override",
    [
        {"sql": "DELETE FROM dbo.customers"},
        {"page_size": 51},
        {"source_revision": 0},
        {"table": "other"},
    ],
)
def test_no_custom_report_queries(override: dict[str, Any]) -> None:
    draft = definition("report-customers")
    draft["steps"][0]["operation"].update(override)
    with pytest.raises(ValidationError):
        Definition.model_validate(draft)


def test_reporting_pins_and_offline_preview() -> None:
    sync = Definition.model_validate(definition("report-customers"))
    step = sync.steps[0]
    assert step.pin[2] == "sqlserver"
    assert {pin[2] for pin in step.pins} == {"sqlserver", "postgresql"}
    assert step.write_action == "report_customers"
    lookup = Definition.model_validate(definition("report-lookup"))
    assert lookup.steps[0].write_action is None
    key = dict(partition="north", customer_id="c1")
    row = batch.Customer.model_validate({**key, "name": "Ana", "updated_at": 100})
    request = DryRun(expected_revision=1, event=key, fixtures={})
    with patch.object(sqlserver.Reporting, "_run") as network:
        assert preview(sync, request)[0].mapped_input == batch.Partition(
            partition="north"
        )
        with pytest.raises(MappingError, match="missing_fixture"):
            preview(lookup, request)
        request.fixtures["report_lookup"] = row
        assert preview(lookup, request)[
            0
        ].mapped_input == batch.CustomerKey.model_validate(key)
        request.event["partition"] = "south"
        with pytest.raises(MappingError, match="report_key_mismatch"):
            preview(lookup, request)
        network.assert_not_called()


@pytest.mark.asyncio
async def test_mixed_or_excessive_reports_are_blocked_before_odbc() -> None:
    db = sqlserver.Reporting(
        sqlserver.SqlServerConfig.model_validate(CONFIG),
        uuid4(),
        Settings(app_env="test"),
    )
    row = batch.Customer(partition="north", customer_id="a", updated_at=100, name="Ana")
    with patch.object(sqlserver.Reporting, "_run") as network:
        for rows in (
            [row, row],
            [row, row.model_copy(update={"partition": "south", "customer_id": "b"})],
            [row.model_copy(update={"customer_id": str(i)}) for i in range(51)],
        ):
            with pytest.raises(sqlserver.Refused):
                await db.apply(rows)
        network.assert_not_called()
