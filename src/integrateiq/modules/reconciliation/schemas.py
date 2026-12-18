from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from integrateiq.connectors.batch import Identifier
from integrateiq.modules.mapping.rules import Name, Rule


class Report(Rule):
    type: Literal["customer_report"]
    partition: Identifier
    tolerance_seconds: int = Field(default=0, ge=0, le=86400)
    compare_name: bool = True


class Shipment(Rule):
    type: Literal["shipment_delivery"]


class Definition(Rule):
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    workflow_id: UUID = Field(strict=False)
    workflow_version: int = Field(ge=1, le=2147483647)
    step_id: Name
    comparison: Report | Shipment = Field(discriminator="type")
    batch_size: int = Field(default=25, ge=1, le=50)
    grace_seconds: int = Field(default=300, ge=0, le=604800)
    interval_seconds: int | None = Field(default=None, ge=60, le=31536000)


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    revision: int
    definition: Definition
    next_due_at: datetime | None


class RunStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    rule_id: UUID
    revision: int
    trigger: str
    status: str
    checked: int
    discrepancies: int
    created_at: datetime
    finished_at: datetime | None
    error_code: str | None


class FindingView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    number: int
    record_key: str
    kind: str
    evidence: dict[str, Any]


class Detail(RunStatus):
    findings: list[FindingView]
    next_after: int | None
