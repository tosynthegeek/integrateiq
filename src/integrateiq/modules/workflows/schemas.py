from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from integrateiq.connectors import order_xml, postgres
from integrateiq.connectors.soap import Order, OrderId, OrderReceipt
from integrateiq.modules.mapping.rules import MappingPlan, Rule, StepRules


class Manual(Rule):
    type: Literal["manual"]


class Webhook(Rule):
    type: Literal["webhook"]
    event_type: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")


class RetryPolicy(Rule):
    max_attempts: int = Field(default=3, ge=1, le=10)
    initial_delay_seconds: int = Field(default=2, ge=1, le=3600)
    max_delay_seconds: int = Field(default=60, ge=1, le=3600)
    jitter: bool = True

    @model_validator(mode="after")
    def validate_delays(self) -> Self:
        if self.initial_delay_seconds > self.max_delay_seconds:
            raise ValueError("Initial retry delay exceeds the maximum")
        return self


class PaymentLookup(Rule):
    type: Literal["http"]
    method: Literal["GET"]
    path: Literal["/payments/{payment_id}"]


class SoapOperation(Rule):
    type: Literal["soap"]
    action: Literal["CreatePurchaseOrder", "GetPurchaseOrder"]
    contract: Literal["orders-v1"]


class LedgerOperation(Rule):
    type: Literal["sql_lookup", "sql_upsert"]
    resource: Literal["order_ledger"]
    key: Literal["order_id"]


class WorkflowStep(StepRules):
    connection_id: UUID = Field(strict=False)
    connection_revision: int = Field(ge=1, le=2147483647)
    operation: PaymentLookup | SoapOperation | LedgerOperation = Field(
        discriminator="type"
    )

    @property
    def pin(self) -> tuple[UUID, int, str]:
        protocol = "rest"
        if isinstance(self.operation, SoapOperation):
            protocol = "soap"
        elif isinstance(self.operation, LedgerOperation):
            protocol = "postgresql"
        return self.connection_id, self.connection_revision, protocol

    @property
    def write_action(self) -> str | None:
        if (
            isinstance(self.operation, SoapOperation)
            and self.operation.action == order_xml.CREATE
        ):
            return order_xml.CREATE
        if self.operation.type == "sql_upsert":
            return postgres.UPSERT
        return None

    @model_validator(mode="after")
    def validate_parameters(self) -> Self:
        fields = self.mapping.fields
        if isinstance(self.operation, (SoapOperation, LedgerOperation)):
            if isinstance(self.operation, SoapOperation):
                model = Order if self.write_action else OrderId
            else:
                model = postgres.Entry if self.write_action else postgres.LedgerKey
            if set(fields) != set(model.model_fields) or any(
                not rule.required or rule.items for rule in fields.values()
            ):
                raise ValueError("Operation requires the exact scalar contract fields")
            if self.write_action and self.assertions:
                raise ValueError("Write proof is enforced by the destination contract")
            return self
        if (
            set(fields) != {"payment_id"}
            or not fields["payment_id"].required
            or fields["payment_id"].items
        ):
            raise ValueError("Payment lookup requires a scalar payment_id mapping")
        return self


class Definition(MappingPlan[WorkflowStep]):
    trigger: Manual | Webhook = Field(discriminator="type")
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)

    @model_validator(mode="after")
    def validate_write_dependencies(self) -> Self:
        verified = False
        order_references: set[str] = set()
        for step in self.steps:
            if isinstance(step.operation, PaymentLookup):
                verified |= step.when is None
            elif step.write_action == order_xml.CREATE:
                if not verified:
                    raise ValueError(
                        "An unconditional payment check must precede order creation"
                    )
                if step.when is None:
                    order_references.add(f"steps.{step.id}.output.external_reference")
            elif step.write_action == postgres.UPSERT:
                reference = step.mapping.fields["erp_reference"]
                if reference.source not in order_references or reference.transform:
                    raise ValueError("Accounting requires the confirmed ERP reference")
        return self


class CreateWorkflow(Rule):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)


class Revision(Rule):
    expected_revision: int = Field(ge=0, le=2147483647)


class SaveDraft(Revision):
    definition: Definition


class PaymentInput(Rule):
    payment_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")


class PaymentOutput(PaymentInput):
    amount_minor: int = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    status: str = Field(min_length=1, max_length=32)


class DryRun(Revision):
    event: dict[str, Any]
    fixtures: dict[str, PaymentOutput | OrderReceipt | postgres.Record] = Field(
        max_length=100
    )


class PreviewStep(BaseModel):
    id: str
    status: Literal["passed", "skipped"]
    mapped_input: (
        PaymentInput | Order | OrderId | postgres.Entry | postgres.LedgerKey | None
    ) = None


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    draft_revision: int
    published_version: int


class Detail(Summary):
    draft: Definition | None


class PublishedSummary(BaseModel):
    id: UUID
    name: str
    version: int
    trigger: Literal["manual", "webhook"]
    payment_only: bool


class VersionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    workflow_id: UUID
    version: int
    draft_revision: int
    published_at: datetime


class Published(VersionSummary):
    definition: Definition
