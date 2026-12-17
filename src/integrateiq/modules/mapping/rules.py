"""Validated declarative rules and structural reference checks."""

from typing import Annotated, Any, Self

from pydantic import (
    MISSING,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from integrateiq.modules.mapping.contracts import check_contract
from integrateiq.modules.mapping.transforms import EnumMap, Scale, Transform, transform

type Scalar = str | int | bool | None
type Name = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]
type Path = Annotated[
    str,
    Field(
        max_length=512,
        pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}(\.[a-zA-Z][a-zA-Z0-9_-]{0,63}){0,15}$",
    ),
]


class Rule(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, serialize_by_alias=True
    )


class Criterion(Rule):
    left: Path
    equals: Scalar | MISSING = MISSING
    equals_from: Path | None = None

    @model_validator(mode="after")
    def one_operand(self) -> Self:
        if (self.equals is MISSING) == (self.equals_from is None):
            raise ValueError("Choose exactly one of equals and equals_from")
        return self


class Exists(Rule):
    exists: Path


class All(Rule):
    terms: list[Condition] = Field(alias="and", min_length=1, max_length=32)


class AnyOf(Rule):
    terms: list[Condition] = Field(alias="or", min_length=1, max_length=32)


type Condition = Criterion | Exists | All | AnyOf


class FieldRule(Rule):
    source: Path = Field(alias="from")
    required: bool = False
    default: Scalar | MISSING = MISSING
    transform: Transform | None = None
    args: Scale | EnumMap | None = None
    items: Fields | None = None
    max_items: int | None = Field(default=None, ge=1, le=1000)

    @model_validator(mode="after")
    def check_options(self) -> Self:
        if self.items is not None:
            if self.transform or self.default is not MISSING or self.max_items is None:
                raise ValueError("A list needs max_items and no transform or default")
        elif self.max_items is not None:
            raise ValueError("max_items requires items")
        if self.transform in {
            "minor_units_to_decimal",
            "decimal_to_minor_units",
            "decimal",
        }:
            if not isinstance(self.args, Scale):
                raise ValueError("Decimal conversion requires an explicit scale")
        elif self.transform == "enum":
            if not isinstance(self.args, EnumMap):
                raise ValueError("Enum conversion requires values")
        elif self.args is not None:
            raise ValueError("Unexpected transform arguments")
        if self.default is None and self.required:
            raise ValueError("Required fields cannot default to null")
        if self.transform and self.default is not MISSING and self.default is not None:
            try:
                transform(self.default, self.transform, self.args)
            except ValueError, OverflowError:
                raise ValueError("Invalid transform default") from None
        return self


type Fields = Annotated[dict[Path, FieldRule], Field(min_length=1, max_length=128)]


class MappingSpec(Rule):
    fields: Fields
    source_schema: dict[str, Any] = Field(default_factory=dict)
    target_schema: dict[str, Any] = Field(default_factory=dict)

    _contracts = field_validator("source_schema", "target_schema")(check_contract)


class StepRules(Rule):
    id: Name
    mapping: MappingSpec
    when: Condition | None = None
    assertions: list[Condition] = Field(
        alias="assert", default_factory=list, max_length=64
    )


def _reference(path: str, allowed: set[str], *, item: bool = False) -> None:
    match path.split("."):
        case ["event", _, *_] if not item:
            return
        case ["steps", step, "output", _, *_] if not item and step in allowed:
            return
        case ["item", _, *_] if item:
            return
    raise ValueError("Invalid, unknown or forward field reference")


def _fields(fields: Fields, allowed: set[str], *, item: bool = False) -> None:
    for destination, rule in fields.items():
        parts = destination.split(".")
        if any(".".join(parts[:i]) in fields for i in range(1, len(parts))):
            raise ValueError("Overlapping target paths")
        _reference(rule.source, allowed, item=item)
        if rule.items is not None:
            if item:
                raise ValueError("Nested list mapping is unsupported")
            _fields(rule.items, allowed, item=True)


def _condition(condition: Condition, allowed: set[str], depth: int = 1) -> None:
    if depth > 8:
        raise ValueError("Condition nesting exceeds eight levels")
    if isinstance(condition, Criterion):
        _reference(condition.left, allowed)
        if condition.equals_from:
            _reference(condition.equals_from, allowed)
    elif isinstance(condition, Exists):
        _reference(condition.exists, allowed)
    else:
        for term in condition.terms:
            _condition(term, allowed, depth + 1)


class MappingPlan[Step: StepRules = StepRules](Rule):
    steps: list[Step] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        available: set[str] = set()
        for step in self.steps:
            if step.id in available:
                raise ValueError("Duplicate step ID")
            _fields(step.mapping.fields, available)
            if step.when is not None:
                _condition(step.when, available)
            available.add(step.id)
            for assertion in step.assertions:
                _condition(assertion, available)
        return self
