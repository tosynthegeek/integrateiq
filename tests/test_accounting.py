import json
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from integrateiq.connectors import postgres as pg
from integrateiq.connectors.base import TargetDenied
from integrateiq.core.config import Settings
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.schemas import Definition, DryRun
from integrateiq.modules.workflows.service import preview

EXAMPLES = Path(__file__).parents[1] / "examples"


def workflow() -> dict[str, Any]:
    draft = json.loads((EXAMPLES / "order-workflow.json").read_text())["definition"]
    draft["steps"].append(json.loads((EXAMPLES / "accounting-step.json").read_text()))
    return draft


def fixture() -> DryRun:
    return DryRun.model_validate_json((EXAMPLES / "order-preview.json").read_text())


@pytest.mark.parametrize(
    "changes",
    [
        {"resource": "other_table"},
        {"key": "payment_id"},
        {"type": "sql_delete"},
        {"sql": "SELECT 1"},
        {"columns": ["amount_minor"]},
        {"limit": 1000},
    ],
)
def test_ledger_accepts_only_registered_sql(changes: dict[str, Any]) -> None:
    draft = workflow()
    draft["steps"][2]["operation"].update(changes)
    with pytest.raises(ValidationError):
        Definition.model_validate(draft)


@pytest.mark.parametrize(
    "change", ["skipped", "forged", "missing", "extra", "transform"]
)
def test_ledger_requires_exact_fields_and_confirmed_order(change: str) -> None:
    draft = workflow()
    order, ledger = draft["steps"][1:]
    fields = ledger["mapping"]["fields"]
    if change == "skipped":
        order["when"] = {"exists": "event.order_id"}
    if change == "forged":
        fields["erp_reference"]["from"] = "event.reference"
    if change == "missing":
        del fields["payment_id"]
    if change == "extra":
        fields["organization_id"] = {"from": "event.tenant", "required": True}
    if change == "transform":
        fields["erp_reference"]["transform"] = "strip"
    with pytest.raises(ValidationError):
        Definition.model_validate(draft)


@pytest.mark.parametrize("amount", [True, 1.25, "12500", -1, 10**18, None])
def test_amount_is_exact_bounded_minor_units(amount: Any) -> None:
    with pytest.raises(ValidationError):
        pg.Entry(
            order_id="a",
            payment_id="p",
            amount_minor=amount,
            currency="USD",
            erp_reference="r",
        )


def test_preview_rejects_amount_substitution_and_fabricated_proof() -> None:
    draft = workflow()
    request = fixture()
    with patch.object(pg.asyncpg, "connect") as transport:
        steps = preview(Definition.model_validate(draft), request)
        mapped = steps[2].mapped_input
        assert isinstance(mapped, pg.Entry)
        assert mapped.amount_minor == 12500 and mapped.erp_reference == "preview"
        draft["steps"][2]["mapping"]["fields"]["amount_minor"]["from"] = "event.other"
        request.event["other"] = 12501
        with pytest.raises(MappingError, match="ledger_order_mismatch"):
            preview(Definition.model_validate(draft), request)
        request.fixtures["record_accounting"] = request.fixtures["verify_payment"]
        with pytest.raises(MappingError, match="unexpected_write_fixture"):
            preview(Definition.model_validate(workflow()), request)
        transport.assert_not_called()


def test_connection_configuration_cannot_redirect_the_database() -> None:
    config = pg.PostgresConfig(
        protocol="postgresql", target="accounting", name="Ledger", secret_ref="ledger"
    )
    tenant = uuid4()
    for override in (
        {"host": "postgres"},
        {"target": "platform"},
        {"user": "owner"},
        {"dsn": "postgresql://other"},
    ):
        with pytest.raises(ValidationError):
            pg.PostgresConfig.model_validate({**config.model_dump(), **override})
    credentials = {tenant: {"ledger": SecretStr("synthetic")}}
    local = Settings(app_env="test", local_postgres_credentials=credentials)
    with pytest.raises(TargetDenied):
        pg.validate_target(config, uuid4(), local)
    with pytest.raises(ValidationError):
        Settings(app_env="production", local_postgres_credentials=credentials)
    assert "synthetic" not in repr(local)


def test_lookup_requires_a_matching_fixture_and_supports_assertions() -> None:
    draft = workflow()
    lookup = draft["steps"][2]
    lookup["operation"]["type"] = "sql_lookup"
    lookup["mapping"]["fields"] = {
        "order_id": {"from": "event.order_id", "required": True}
    }
    lookup["assert"] = [
        {
            "left": "steps.record_accounting.output.amount_minor",
            "equals_from": "event.total_minor",
        }
    ]
    draft["steps"] = [lookup]
    definition = Definition.model_validate(draft)
    request = fixture()
    row = pg.Record(
        order_id="PO-001",
        payment_id="pay-001",
        amount_minor=12500,
        currency="USD",
        erp_reference="erp",
        reference=uuid4(),
    )
    request.fixtures = {"record_accounting": row}
    assert preview(definition, request)[0].status == "passed"
    row.amount_minor = 1
    with pytest.raises(MappingError, match="assertion"):
        preview(definition, request)
    row.order_id = "different"
    with pytest.raises(MappingError, match="order_id_mismatch"):
        preview(definition, request)
