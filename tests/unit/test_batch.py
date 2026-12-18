import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from integrateiq.connectors import batch, customers
from integrateiq.modules.executions.checkpoints import Cursor
from integrateiq.modules.workflows.schemas import Definition

WINDOW = batch.Window((100, "a"), 7, 2)


def change(key: str) -> dict[str, Any]:
    return {
        "updated_at": 100,
        "customer_id": key,
        "data": dict(partition="north", updated_at=100, customer_id=key, name="Anna"),
    }


def test_only_bad_payloads_with_known_keys_are_quarantined() -> None:
    item = change("b")
    page = dict(snapshot=7, rows=[item], more=False)
    item["data"]["partition"] = "south"
    with pytest.raises(ValueError, match="key mismatch"):
        customers.parse(page, "north", WINDOW)
    item["data"] = {"name": ""}
    assert customers.parse(page, "north", WINDOW).rows == [batch.Row((100, "b"), None)]
    del item["customer_id"]
    with pytest.raises(ValidationError):
        customers.parse(page, "north", WINDOW)


@pytest.mark.parametrize(
    ("keys", "snapshot", "more"),
    [
        ("a", 7, False),
        ("bb", 7, False),
        ("cb", 7, False),
        ("bcd", 7, False),
        ("b", 7, True),
        ("b", 8, False),
        ("", 7, False),
    ],
)
def test_refuse_inconsistent_page(keys: str, snapshot: int, more: bool) -> None:
    page = dict(snapshot=snapshot, rows=[change(k) for k in keys], more=more)
    with pytest.raises(ValueError):
        customers.parse(page, "north", WINDOW)


def test_overlap_only_applies_at_scan_boundary() -> None:
    cursor = Cursor("sync_customers", "north", 1, 100, (100, "a", 7))
    assert cursor.window(2, 10) == WINDOW
    complete = Cursor("sync_customers", "north", 2, 100)
    assert complete.window(2, 10) == batch.Window((90, ""), None, 2)
    assert complete.window(2, 300).after == (0, "")
    assert complete.window(2, 0).after == (100, "")


@pytest.mark.parametrize(
    "override",
    [
        {"path": "/other"},
        {"sql": "SELECT 1"},
        {"page_size": 0},
        {"page_size": 51},
        {"overlap_seconds": -1},
        {"overlap_seconds": 86401},
        {"source_revision": 0},
    ],
)
def test_only_bounded_approved_operations(override: dict[str, Any]) -> None:
    path = Path(__file__).resolve().parents[2] / "examples/sync-customers.json"
    definition = json.loads(path.read_text())["definition"]
    definition["steps"][0]["operation"].update(override)
    with pytest.raises(ValidationError):
        Definition.model_validate(definition)
