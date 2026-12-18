"""A bounded, deterministic one-order shipment CSV contract."""

import csv
import io
import re
from hashlib import sha256

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_BYTES = 4096
MAX_FILES = 100
IDENTIFIER = r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}"
FILENAME = re.compile(rf"shipment-({IDENTIFIER})\.csv")
COLUMNS = ("order_id", "customer_name", "erp_reference", "ledger_reference")


class InvalidShipment(ValueError):
    pass


class Key(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, frozen=True
    )
    order_id: str = Field(pattern=rf"^{IDENTIFIER}$")

    @property
    def filename(self) -> str:
        return f"shipment-{self.order_id}.csv"


class Shipment(Key):
    customer_name: str = Field(min_length=1, max_length=120)
    erp_reference: str = Field(pattern=rf"^{IDENTIFIER}$")
    ledger_reference: str = Field(
        pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$"
    )

    @field_validator("customer_name")
    @classmethod
    def safe_text(cls, value: str) -> str:
        if (
            not value.isprintable()
            or value != value.strip()
            or value.startswith(("=", "+", "-", "@"))
        ):
            raise ValueError("Invalid CSV field")
        return value

    def encode(self) -> bytes:
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, lineterminator="\r\n")
        writer.writerow(COLUMNS)
        writer.writerow([getattr(self, column) for column in COLUMNS])
        return stream.getvalue().encode("utf-8")

    @property
    def digest(self) -> str:
        return sha256(self.encode()).hexdigest()


class Filter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    prefix: str = Field(pattern=rf"^{IDENTIFIER}$")


class Listing(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    files: list[str] = Field(max_length=MAX_FILES)

    @field_validator("files")
    @classmethod
    def check_names(cls, files: list[str]) -> list[str]:
        if any(not FILENAME.fullmatch(name) for name in files) or len(
            set(files)
        ) != len(files):
            raise ValueError("Invalid shipment listing")
        return sorted(files)


def decode(data: bytes, expected: Key) -> Shipment:
    if not 0 < len(data) <= MAX_BYTES:
        raise InvalidShipment("Invalid shipment size")
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
        if tuple(next(reader)) != COLUMNS:
            raise ValueError
        row = Shipment.model_validate(dict(zip(COLUMNS, next(reader), strict=True)))
        if next(reader, None) is not None or row.order_id != expected.order_id:
            raise ValueError
        if row.encode() != data:
            raise ValueError
    except ValueError, StopIteration, csv.Error:
        raise InvalidShipment("Invalid shipment CSV") from None
    return row
