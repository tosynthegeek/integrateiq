"""Allowlisted scalar conversions. Money leaves the engine as text or minor units."""

import re
from datetime import UTC, date, datetime
from decimal import Context, Decimal, DecimalException, Inexact, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type Transform = Literal[
    "strip",
    "lower",
    "upper",
    "enum",
    "boolean",
    "date",
    "datetime",
    "decimal",
    "minor_units_to_decimal",
    "decimal_to_minor_units",
]


class Scale(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scale: int = Field(ge=0, le=9)


class EnumMap(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    values: dict[str, str] = Field(min_length=1, max_length=256)


def money(value: object, operation: Transform, scale: int) -> str | int:
    if type(value) is int:
        if abs(value) >= 10**38:
            raise ValueError
    elif not (
        isinstance(value, str)
        and operation != "minor_units_to_decimal"
        and len(value) <= 50
        and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value)
    ):
        raise ValueError

    # Reject precision loss instead of silently rounding financial values.
    with localcontext(Context(prec=38)) as context:
        context.traps[Inexact] = True
        try:
            amount = Decimal(value)
            if operation == "minor_units_to_decimal":
                amount = amount.scaleb(-scale)
            exact = amount.quantize(Decimal(1).scaleb(-scale))
            if operation == "decimal_to_minor_units":
                return int(exact.scaleb(scale))
            return format(exact, "f")
        except DecimalException:
            raise ValueError from None


def transform(
    value: object, operation: Transform, args: Scale | EnumMap | None
) -> str | int | bool:
    if isinstance(args, Scale):
        return money(value, operation, args.scale)
    if operation == "boolean":
        if isinstance(value, bool):
            return value
        if type(value) is int and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().lower() in (
            "true",
            "false",
            "1",
            "0",
        ):
            return value.strip().lower() in ("true", "1")
        raise ValueError
    if not isinstance(value, str):
        raise ValueError
    if isinstance(args, EnumMap) and value in args.values:
        return args.values[value]
    match operation:
        case "strip":
            return value.strip()
        case "lower":
            return value.strip().lower()
        case "upper":
            return value.strip().upper()
        case "date":
            return date.fromisoformat(value).isoformat()
        case "datetime":
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                raise ValueError
            return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    raise ValueError
