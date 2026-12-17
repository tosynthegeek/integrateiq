from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from integrateiq.modules.mapping import MappingError, MappingPlan, check_output, prepare
from integrateiq.modules.mapping.rules import StepRules

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/order-mapping.json"
ORDER = {
    "order_id": "order-001",
    "payment_id": "pay-001",
    "total_minor": 12500,
    "currency": "USD",
    "customer": {"name": "  Alex  "},
}
PAID = {
    "payment_id": "pay-001",
    "amount_minor": 12500,
    "currency": "USD",
    "status": "paid",
}


def step(fields: dict[str, Any], **options: Any) -> StepRules:
    return MappingPlan.model_validate(
        {"steps": [{"id": "first", "mapping": {"fields": fields}, **options}]}
    ).steps[0]


def test_payment_to_erp_example() -> None:
    plan = MappingPlan.model_validate_json(EXAMPLE.read_text())
    assert MappingPlan.model_validate_json(plan.model_dump_json()) == plan
    verify, erp = plan.steps
    assert prepare(verify, ORDER, {}) == {"payment_id": "pay-001"}
    check_output(verify, ORDER, {}, PAID)
    assert prepare(erp, ORDER, {"verify_payment": PAID}) == {
        "PurchaseOrderID": "order-001",
        "CustomerName": "Alex",
        "Amount": "125.00",
        "CurrencyCode": "USD",
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("payment_id", "pay-002"),
        ("status", "pending"),
        ("amount_minor", 12501),
        ("amount_minor", 12500.0),
        ("currency", "EUR"),
        ("currency", None),
    ],
)
def test_payment_assertions_reject_mismatch(key: str, value: object) -> None:
    verify = MappingPlan.model_validate_json(EXAMPLE.read_text()).steps[0]
    with pytest.raises(MappingError, match="assertion"):
        check_output(verify, ORDER, {"verify_payment": PAID}, PAID | {key: value})


def test_contract_checks_and_sanitized_errors() -> None:
    verify, erp = MappingPlan.model_validate_json(EXAMPLE.read_text()).steps
    with pytest.raises(MappingError) as source:
        prepare(verify, ORDER | {"total_minor": "sensitive-data"}, {})
    assert source.value.code == "source_schema"
    assert source.value.field == "total_minor"
    assert "sensitive-data" not in str(source.value)
    with pytest.raises(MappingError) as target:
        prepare(erp, ORDER | {"customer": {"name": "  "}}, {"verify_payment": PAID})
    assert target.value.code == "target_schema"
    assert target.value.field == "CustomerName"


def test_missing_null_and_falsy_values() -> None:
    rule = step(
        {
            "customer.nickname": {"from": "event.nickname", "default": "Guest"},
            "customer.alias": {"from": "event.alias", "default": "Guest"},
            "optional": {"from": "event.absent"},
            "zero": {"from": "event.zero", "default": 5},
            "flag": {"from": "event.flag", "default": True},
        }
    )
    assert prepare(rule, {"nickname": None, "zero": 0, "flag": False}, {}) == {
        "customer": {"nickname": None, "alias": "Guest"},
        "zero": 0,
        "flag": False,
    }


@pytest.mark.parametrize("record", [{}, {"field": None}])
def test_required_value(record: dict[str, Any]) -> None:
    rule = step({"result": {"from": "event.field", "required": True}})
    with pytest.raises(MappingError, match="required"):
        prepare(rule, record, {})


@pytest.mark.parametrize(
    ("op", "value", "args", "expected"),
    [
        ("upper", " abc ", None, "ABC"),
        ("lower", " ABC ", None, "abc"),
        ("enum", "P", {"values": {"P": "paid"}}, "paid"),
        ("boolean", "False", None, False),
        ("boolean", 1, None, True),
        ("date", "2024-02-29", None, "2024-02-29"),
        ("datetime", "2025-01-01T00:00:01+01:00", None, "2024-12-31T23:00:01Z"),
        ("minor_units_to_decimal", -7, {"scale": 3}, "-0.007"),
        ("minor_units_to_decimal", 0, {"scale": 0}, "0"),
        ("decimal", "12.3", {"scale": 2}, "12.30"),
        (
            "decimal_to_minor_units",
            "9007199254740993.11",
            {"scale": 2},
            900719925474099311,
        ),
    ],
)
def test_transforms(op: str, value: object, args: object, expected: object) -> None:
    rule = step({"out": {"from": "event.value", "transform": op, "args": args}})
    result = prepare(rule, {"value": value}, {})
    assert result and result["out"] == expected
    assert type(result["out"]) is type(expected)


@pytest.mark.parametrize(
    ("op", "value", "args"),
    [
        ("boolean", "yes", None),
        ("lower", 1, None),
        ("enum", "other", {"values": {"P": "paid"}}),
        ("date", "2025-02-29", None),
        ("datetime", "2025-01-01T00:00:00", None),
        ("minor_units_to_decimal", True, {"scale": 2}),
        ("minor_units_to_decimal", "1200", {"scale": 2}),
        ("decimal_to_minor_units", "1.001", {"scale": 2}),
        ("decimal", "NaN", {"scale": 2}),
        ("decimal", 1.1, {"scale": 2}),
        ("decimal", "1e3", {"scale": 2}),
        ("decimal", 10**38, {"scale": 0}),
    ],
)
def test_invalid_conversion(op: str, value: object, args: object) -> None:
    rule = step({"out": {"from": "event.value", "transform": op, "args": args}})
    with pytest.raises(MappingError, match="conversion"):
        prepare(rule, {"value": value}, {})


def test_bounded_item_mapping_without_mutation() -> None:
    rule = step(
        {
            "order.rows": {
                "from": "event.lines",
                "max_items": 2,
                "items": {
                    "SKU": {"from": "item.sku", "required": True, "transform": "upper"}
                },
            }
        }
    )
    event = {"lines": [{"sku": "a"}, {"sku": "b"}]}
    original = deepcopy(event)
    assert prepare(rule, event, {}) == {"order": {"rows": [{"SKU": "A"}, {"SKU": "B"}]}}
    assert event == original
    with pytest.raises(MappingError, match="list_limit"):
        prepare(rule, {"lines": [{}] * 3}, {})
    with pytest.raises(MappingError, match="expected_records"):
        prepare(rule, {"lines": [1]}, {})
    with pytest.raises(MappingError) as error:
        prepare(rule, {"lines": [{"sku": "a"}, {}]}, {})
    assert error.value.field == "order.rows.1.SKU"


def test_nested_conditions_and_explicit_null() -> None:
    rule = step(
        {"out": {"from": "event.flag"}},
        when={
            "and": [
                {"exists": "event.optional"},
                {
                    "or": [
                        {"left": "event.flag", "equals": True},
                        {"left": "event.mode", "equals": "force"},
                    ]
                },
            ]
        },
    )
    assert prepare(rule, {"flag": True}, {}) is None
    assert prepare(rule, {"optional": None, "flag": 1}, {}) is None
    assert prepare(rule, {"optional": None, "flag": True}, {}) == {"out": True}
    assert prepare(rule, {"optional": None, "mode": "force"}, {}) == {}


def test_missing_paths_do_not_compare_equal() -> None:
    rule = step(
        {"out": {"from": "event.id"}},
        when={"left": "event.a", "equals_from": "event.b"},
    )
    assert prepare(rule, {}, {}) is None
    assert prepare(rule, {"a": None, "b": None}, {}) == {}


@pytest.mark.parametrize(
    "path",
    [
        "event",
        "event..x",
        "event.rows[0]",
        "event.__class__",
        "item.sku",
        "steps.first.output.id",
        "steps.later.output.id",
        "steps.unknown.output.id",
        "env.secret",
        "event." + "a." * 16 + "end",
    ],
)
def test_invalid_reference(path: str) -> None:
    with pytest.raises(ValidationError):
        MappingPlan.model_validate(
            {
                "steps": [
                    {"id": "first", "mapping": {"fields": {"out": {"from": path}}}},
                    {
                        "id": "later",
                        "mapping": {"fields": {"out": {"from": "event.id"}}},
                    },
                ]
            }
        )


@pytest.mark.parametrize(
    "options",
    [
        {"transform": "eval"},
        {"transform": "decimal"},
        {"transform": "strip", "args": {"scale": 2}},
        {"transform": "decimal", "args": {"scale": -1}},
        {"items": {"sku": {"from": "item.sku"}}},
        {"items": {"sku": {"from": "event.sku"}}, "max_items": 1},
        {"items": {"sku": {"from": "item.sku"}}, "max_items": 1001},
        {"max_items": 10},
        {"required": "yes"},
        {"unknown": True},
    ],
)
def test_invalid_fields_rejected_before_execution(options: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        step({"out": {"from": "event.x", **options}})


def test_overlapping_targets_and_duplicate_steps() -> None:
    field = {"from": "event.id"}
    with pytest.raises(ValidationError, match="Overlapping"):
        step({"order": field, "order.id": field})
    valid = step({"out": field})
    with pytest.raises(ValidationError, match="Duplicate"):
        MappingPlan(steps=[valid, valid])


@pytest.mark.parametrize(
    "condition",
    [
        {"left": "event.id", "equals": None, "equals_from": "event.id"},
        {"left": "event.id"},
        {"and": []},
        {"exists": "steps.first.output.id"},
        {"left": "event.id", "equals_from": "steps.later.output.id"},
    ],
)
def test_invalid_conditions(condition: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        step({"out": {"from": "event.id"}}, when=condition)


def test_nested_condition_limit_and_future_assertion() -> None:
    condition: dict[str, Any] = {"exists": "event.id"}
    for _ in range(8):
        condition = {"and": [condition]}
    with pytest.raises(ValidationError, match="nesting"):
        step({"out": {"from": "event.id"}}, when=condition)
    with pytest.raises(ValidationError):
        step(
            {"out": {"from": "event.id"}},
            **{"assert": [{"exists": "steps.later.output.id"}]},
        )


@pytest.mark.parametrize(
    "contract",
    [
        {"type": "unknown"},
        {"properties": {"id": {"$ref": "https://invalid.example/file"}}},
        {"items": {"$dynamicRef": "file:///invalid"}},
        {"pattern": "unsupported"},
    ],
)
def test_contracts_are_checked_offline(contract: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MappingPlan.model_validate(
            {
                "steps": [
                    {
                        "id": "read",
                        "mapping": {
                            "fields": {"id": {"from": "event.id"}},
                            "source_schema": contract,
                        },
                    }
                ]
            }
        )


def test_fallback_is_validated_and_transformed() -> None:
    field = {
        "from": "event.total",
        "transform": "minor_units_to_decimal",
        "args": {"scale": 2},
    }
    with pytest.raises(ValidationError, match="Invalid transform default"):
        step({"amount": field | {"default": "not-an-integer"}})
    with pytest.raises(ValidationError, match="cannot default to null"):
        step({"amount": field | {"required": True, "default": None}})
    assert prepare(step({"amount": field | {"default": 0}}), {}, {}) == {
        "amount": "0.00"
    }


def test_list_limit_precedes_item_validation() -> None:
    rule = step(
        {
            "items": {
                "from": "event.items",
                "max_items": 1,
                "items": {"sku": {"from": "item.sku"}},
            }
        }
    )
    with pytest.raises(MappingError, match="list_limit"):
        prepare(rule, {"items": [None, None]}, {})


def test_explicit_null_is_preserved_during_round_trip() -> None:
    rule = step(
        {
            "out": {"from": "event.missing", "default": None},
            "omitted": {"from": "event.missing"},
        },
        when={"left": "event.value", "equals": None},
    )
    plan = MappingPlan.model_validate_json(MappingPlan(steps=[rule]).model_dump_json())
    assert prepare(plan.steps[0], {"value": None}, {}) == {"out": None}
    assert prepare(plan.steps[0], {}, {}) is None


def test_json_schema_is_available_for_the_workflow_editor() -> None:
    assert "steps" in MappingPlan.model_json_schema()["properties"]
