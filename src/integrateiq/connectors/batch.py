"""Fixed contracts for bounded, ordered imports."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from integrateiq.connectors.shipments import IDENTIFIER, Shipment

type Identifier = Annotated[str, Field(pattern=rf"^{IDENTIFIER}$")]
type Timestamp = Annotated[int, Field(ge=0, le=253402300799)]
type Position = tuple[int, str]


class Partition(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, hide_input_in_errors=True
    )
    partition: Identifier


class CustomerKey(Partition):
    customer_id: Identifier


class Customer(CustomerKey):
    updated_at: Timestamp
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not value.isprintable() or value.strip() != value:
            raise ValueError("Invalid name")
        return value

    @property
    def key(self) -> str:
        return f"{self.partition}/{self.customer_id}/{self.updated_at}"

    @property
    def digest(self) -> str:
        return sha256(self.canonical()).hexdigest()

    def canonical(self) -> bytes:
        return self.model_dump_json().encode()


@dataclass(frozen=True)
class Window:
    after: Position
    snapshot: int | None
    limit: int


@dataclass(frozen=True)
class Row:
    position: Position
    value: Customer | Shipment | None  # None is a quarantinable payload at a known key.


@dataclass(frozen=True)
class Page:
    rows: list[Row]
    snapshot: int
    more: bool

    def validate(self, window: Window, *, mutable: bool = False) -> None:
        if (
            (
                window.snapshot is not None
                and (
                    self.snapshot != window.snapshot or (not mutable and not self.rows)
                )
            )
            or len(self.rows) > window.limit
            or (self.more and len(self.rows) != window.limit)
        ):
            raise ValueError("Invalid page boundary")
        previous = window.after
        for row in self.rows:
            if row.position <= previous:
                raise ValueError("Unordered source")
            previous = row.position
