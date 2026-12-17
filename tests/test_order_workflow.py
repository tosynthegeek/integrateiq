import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from integrateiq.connectors import http
from integrateiq.modules.mapping import MappingError
from integrateiq.modules.workflows.schemas import Definition, DryRun
from integrateiq.modules.workflows.service import preview

EXAMPLES = Path(__file__).parents[1] / "examples"


def definition() -> dict[str, Any]:
    return json.loads((EXAMPLES / "order-workflow.json").read_text())["definition"]


def fixture() -> DryRun:
    return DryRun.model_validate_json((EXAMPLES / "order-preview.json").read_text())


def test_payment_must_be_unconditional_even_without_output_references() -> None:
    workflow = definition()
    payment, order = workflow["steps"]
    order["mapping"]["fields"]["CurrencyCode"]["from"] = "event.currency"
    payment["when"] = {"exists": "event.payment_id"}
    with pytest.raises(ValidationError, match="unconditional payment"):
        Definition.model_validate(workflow)
    workflow["steps"] = [order]
    with pytest.raises(ValidationError, match="unconditional payment"):
        Definition.model_validate(workflow)


@pytest.mark.parametrize(
    "change",
    [
        {"contract": "orders-v2"},
        {"action": "Other"},
        {"wsdl": "https://example.org/custom.wsdl"},
    ],
)
def test_only_registered_operations_are_accepted(change: dict[str, str]) -> None:
    workflow = definition()
    workflow["steps"][1]["operation"].update(change)
    with pytest.raises(ValidationError):
        Definition.model_validate(workflow)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("Amount", 12501, "order_payment_mismatch"),
        ("PurchaseOrderID", "PO-OTHER", "order_id_mismatch"),
    ],
)
def test_draft_cannot_substitute_a_different_order_or_amount(
    field: str, value: str | int, code: str
) -> None:
    workflow = definition()
    workflow["steps"][1]["mapping"]["fields"][field]["from"] = "event.other"
    request = fixture()
    request.event["other"] = value
    with pytest.raises(MappingError) as failure:
        preview(Definition.model_validate(workflow), request)
    assert failure.value.code == code


def test_preview_validates_offline_and_rejects_write_fixtures() -> None:
    workflow = Definition.model_validate(definition())
    request = fixture()
    with patch.object(http, "request") as transport:
        assert preview(workflow, request)[1].status == "passed"
        request.fixtures["create_purchase_order"] = request.fixtures["verify_payment"]
        with pytest.raises(MappingError) as failure:
            preview(workflow, request)
        assert failure.value.code == "unexpected_write_fixture"
        transport.assert_not_called()
