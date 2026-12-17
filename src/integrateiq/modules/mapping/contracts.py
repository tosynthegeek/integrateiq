"""Small, offline JSON Schema profile for source and target records."""

from collections.abc import Iterator
from itertools import islice
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

KEYWORDS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "minItems",
    "maxItems",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "const",
    "enum",
    "title",
    "description",
}


class MappingError(ValueError):
    """Safe runtime failure with no submitted values or schema error messages."""

    def __init__(self, code: str, field: str = "") -> None:
        self.code = code
        self.field = field
        super().__init__(code, field)


def _schemas(schema: dict[str, Any], depth: int = 0) -> Iterator[dict[str, Any]]:
    if depth > 12 or not isinstance(schema, dict) or schema.keys() - KEYWORDS:
        raise ValueError("Unsupported or over-nested JSON Schema")
    yield schema
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("Invalid schema properties")
    for child in properties.values():
        yield from _schemas(child, depth + 1)
    if "items" in schema:
        yield from _schemas(schema["items"], depth + 1)
    if not isinstance(schema.get("additionalProperties", True), bool):
        raise ValueError("additionalProperties must be a boolean")


def check_contract(schema: dict[str, Any]) -> dict[str, Any]:
    if next(islice(_schemas(schema), 512, None), None) is not None:
        raise ValueError("Contract has too many fields")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ValueError("Invalid JSON Schema") from None
    return schema


def validate_record(
    record: dict[str, Any], contract: dict[str, Any], stage: str
) -> None:
    if contract:
        error = next(Draft202012Validator(contract).iter_errors(record), None)
        if error is not None:
            raise MappingError(stage, ".".join(map(str, error.path)))
