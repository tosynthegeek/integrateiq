from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class WorkflowStep(StepRules):
    connection_id: UUID = Field(strict=False)
    connection_revision: int = Field(ge=1, le=2147483647)
    operation: PaymentLookup | SoapOperation = Field(discriminator="type")

    @model_validator(mode="after")
    def validate_parameters(self) -> Self:
        fields = self.mapping.fields
        if isinstance(self.operation, SoapOperation):
            create = self.operation.action == "CreatePurchaseOrder"
            required = Order.model_fields if create else OrderId.model_fields
            if set(fields) != set(required) or any(
                not rule.required or rule.items for rule in fields.values()
            ):
                raise ValueError(
                    "SOAP operation requires the exact scalar order fields"
                )
            if create and self.assertions:
                raise ValueError("Write proof is enforced by the order contract")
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
    def payment_before_order(self) -> Self:
        verified = False
        for step in self.steps:
            if isinstance(step.operation, PaymentLookup):
                verified |= step.when is None
            elif step.operation.action == "CreatePurchaseOrder" and not verified:
                raise ValueError(
                    "An unconditional payment verification must precede order creation"
                )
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
    fixtures: dict[str, PaymentOutput | OrderReceipt] = Field(max_length=100)


class PreviewStep(BaseModel):
    id: str
    status: Literal["passed", "skipped"]
    mapped_input: PaymentInput | Order | OrderId | None = None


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
