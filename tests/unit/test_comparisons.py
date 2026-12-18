from typing import Any

import pytest
from pydantic import ValidationError

from integrateiq.connectors.batch import Customer
from integrateiq.modules.reconciliation.compare import customer
from integrateiq.modules.reconciliation.schemas import Definition, Report

EXPECTED = Customer(partition="north", customer_id="a", name="Anaïs", updated_at=100)
SPEC = Report(type="customer_report", partition="north", tolerance_seconds=2)


@pytest.mark.parametrize(
    ("stamp", "name", "kind"),
    [
        (98, "Anai\u0308s", None),
        (102, "Anaïs", None),
        (97, "Other", "late"),
        (103, "Anaïs", "mismatch"),
        (101, "Other", "mismatch"),
    ],
)
def test_tolerance_and_normalization(stamp: int, name: str, kind: str | None) -> None:
    actual = EXPECTED.model_copy(update={"updated_at": stamp, "name": name})
    diff = customer(SPEC, EXPECTED, [actual])
    assert (diff.kind if diff else None) == kind
    if diff:
        assert name not in str(diff.evidence)
    if stamp == 101:
        assert (
            customer(
                SPEC.model_copy(update={"compare_name": False}), EXPECTED, [actual]
            )
            is None
        )


def test_missing_duplicate_and_untrusted_evidence_are_distinct() -> None:
    for observations, kind in (
        ([], "missing"),
        (None, "unverifiable"),
        ([EXPECTED, EXPECTED], "duplicate"),
        ([EXPECTED.model_copy(update={"partition": "south"})], "unverifiable"),
    ):
        diff = customer(SPEC, EXPECTED, observations)
        assert diff and diff.kind == kind


@pytest.mark.parametrize(
    "changes",
    [
        {"batch_size": 51},
        {"batch_size": 0},
        {"grace_seconds": -1},
        {"interval_seconds": 5},
        {
            "comparison": {
                "type": "customer_report",
                "partition": "a",
                "sql": "select 1",
            }
        },
        {"comparison": {"type": "shipment_delivery", "repair": True}},
    ],
)
def test_reject_unbounded_or_unapproved_checks(changes: dict[str, Any]) -> None:
    spec = dict(
        name="Demo",
        workflow_id="11111111-1111-1111-1111-111111111111",
        workflow_version=1,
        step_id="upload",
        comparison={"type": "shipment_delivery"},
    )
    with pytest.raises(ValidationError):
        Definition.model_validate({**spec, **changes})
