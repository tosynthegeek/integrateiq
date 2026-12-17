"""Pure step preparation and post-call checks. No connectors or storage."""

from typing import Any

from pydantic import MISSING

from integrateiq.modules.mapping.contracts import MappingError, validate_record
from integrateiq.modules.mapping.rules import (
    All,
    AnyOf,
    Condition,
    Exists,
    Fields,
    StepRules,
)
from integrateiq.modules.mapping.transforms import transform

type Record = dict[str, Any]
type Outputs = dict[str, Record]


def _lookup(path: str, context: Record) -> object:
    value: object = context
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return MISSING
        value = value[part]
    return value


def _matches(condition: Condition, context: Record) -> bool:
    if isinstance(condition, All):
        return all(_matches(child, context) for child in condition.terms)
    if isinstance(condition, AnyOf):
        return any(_matches(child, context) for child in condition.terms)
    if isinstance(condition, Exists):
        return _lookup(condition.exists, context) is not MISSING
    left = _lookup(condition.left, context)
    right = (
        _lookup(condition.equals_from, context)
        if condition.equals_from
        else condition.equals
    )
    # Avoid Python's implicit True == 1 and numeric comparisons with floats.
    return (
        type(left) in (str, int, bool, type(None))
        and type(left) is type(right)
        and left == right
    )


def _map(fields: Fields, context: Record, prefix: str = "") -> Record:
    result: Record = {}
    for target, rule in fields.items():
        field = prefix + target
        value = _lookup(rule.source, context)
        if value is MISSING:
            value = rule.default
        if rule.required and (value is MISSING or value is None):
            raise MappingError("required", field)
        if value is MISSING:
            continue
        if value is not None:
            if rule.items is not None:
                if not isinstance(value, list):
                    raise MappingError("expected_records", field)
                if rule.max_items is None or len(value) > rule.max_items:
                    raise MappingError("list_limit", field)
                if not all(isinstance(item, dict) for item in value):
                    raise MappingError("expected_records", field)
                value = [
                    _map(rule.items, {"item": item}, f"{field}.{index}.")
                    for index, item in enumerate(value)
                ]
            elif rule.transform:
                try:
                    value = transform(value, rule.transform, rule.args)
                except ValueError, OverflowError:
                    raise MappingError("conversion", field) from None
            elif type(value) not in (str, int, bool):
                raise MappingError("expected_scalar", field)

        parent = result
        *parents, name = target.split(".")
        for path in parents:
            parent = parent.setdefault(path, {})
        parent[name] = value
    return result


def _context(event: Record, outputs: Outputs) -> Record:
    return {
        "event": event,
        "steps": {key: {"output": value} for key, value in outputs.items()},
    }


def prepare(step: StepRules, event: Record, outputs: Outputs) -> Record | None:
    """Map a validated step. None indicates an intentionally skipped step."""
    validate_record(event, step.mapping.source_schema, "source_schema")
    context = _context(event, outputs)
    if step.when is not None and not _matches(step.when, context):
        return None
    mapped = _map(step.mapping.fields, context)
    validate_record(mapped, step.mapping.target_schema, "target_schema")
    return mapped


def check_output(
    step: StepRules, event: Record, outputs: Outputs, current: Record
) -> None:
    """Require every assertion before the caller can persist step success."""
    context = _context(event, outputs | {step.id: current})
    for index, condition in enumerate(step.assertions):
        if not _matches(condition, context):
            raise MappingError("assertion", f"{step.id}.assert.{index}")
