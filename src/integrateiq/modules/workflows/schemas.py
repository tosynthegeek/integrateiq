from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from integrateiq.connectors import (
    batch,
    customers,
    order_xml,
    postgres,
    sftp,
    shipments,
)
from integrateiq.connectors.soap import Order, OrderId, OrderReceipt
from integrateiq.modules.mapping.contracts import validate_record
from integrateiq.modules.mapping.rules import MappingPlan, Rule, StepRules
from integrateiq.modules.triggers.timing import ScheduleTrigger


class Gateway(Rule):
    type: Literal["gateway"]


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


class ShipmentUpload(Rule):
    type: Literal["sftp_upload"]
    format: Literal["csv"]
    filename_from: Literal["event.order_id"]


class ShipmentRead(Rule):
    type: Literal["sftp_list", "sftp_download"]
    format: Literal["csv"]


class CustomerPut(Rule):
    type: Literal["customer_put"]


class ReportLookup(Rule):
    type: Literal["report_lookup"]


type ImportType = Literal["sync_customers", "import_shipments", "report_customers"]


class BatchImport(Rule):
    type: ImportType
    source_id: UUID = Field(strict=False)
    source_revision: int = Field(ge=1, le=2147483647)
    page_size: int = Field(default=25, ge=1, le=50)
    overlap_seconds: int = Field(default=300, ge=0, le=86400)

    @property
    def source_pin(self) -> tuple[UUID, int, str]:
        return (
            self.source_id,
            self.source_revision,
            {
                "sync_customers": "rest",
                "import_shipments": "sftp",
                "report_customers": "postgresql",
            }[self.type],
        )


class WorkflowStep(StepRules):
    connection_id: UUID = Field(strict=False)
    connection_revision: int = Field(ge=1, le=2147483647)
    operation: (
        PaymentLookup
        | SoapOperation
        | LedgerOperation
        | ShipmentUpload
        | ShipmentRead
        | CustomerPut
        | BatchImport
        | ReportLookup
    ) = Field(discriminator="type")

    @property
    def pin(self) -> tuple[UUID, int, str]:
        protocol = "rest"
        if isinstance(self.operation, SoapOperation):
            protocol = "soap"
        elif (
            isinstance(self.operation, ReportLookup)
            or self.operation.type == "report_customers"
        ):
            protocol = "sqlserver"
        elif isinstance(self.operation, (LedgerOperation, BatchImport)):
            protocol = "postgresql"
        elif isinstance(self.operation, (ShipmentUpload, ShipmentRead)):
            protocol = "sftp"
        return self.connection_id, self.connection_revision, protocol

    @property
    def pins(self) -> set[tuple[UUID, int, str]]:
        pins = {self.pin}
        if isinstance(self.operation, BatchImport):
            pins.add(self.operation.source_pin)
        return pins

    @property
    def write_action(self) -> str | None:
        if (
            isinstance(self.operation, SoapOperation)
            and self.operation.action == order_xml.CREATE
        ):
            return order_xml.CREATE
        if isinstance(self.operation, CustomerPut):
            return customers.PUT
        if isinstance(self.operation, BatchImport):
            return self.operation.type
        if isinstance(self.operation, ShipmentUpload):
            return sftp.UPLOAD
        if self.operation.type == "sql_upsert":
            return postgres.UPSERT
        return None

    @model_validator(mode="after")
    def validate_parameters(self) -> Self:
        fields = self.mapping.fields
        if isinstance(self.operation, CustomerPut):
            model = batch.Customer
        elif isinstance(self.operation, ReportLookup):
            model = batch.CustomerKey
        elif isinstance(self.operation, BatchImport):
            model = batch.Partition
        elif isinstance(self.operation, PaymentLookup):
            model = PaymentInput
        elif isinstance(self.operation, SoapOperation):
            model = Order if self.write_action else OrderId
        elif isinstance(self.operation, LedgerOperation):
            model = postgres.Entry if self.write_action else postgres.LedgerKey
        elif isinstance(self.operation, ShipmentUpload):
            model = shipments.Shipment
        else:
            model = (
                shipments.Filter
                if self.operation.type == "sftp_list"
                else shipments.Key
            )
        if set(fields) != set(model.model_fields) or any(
            not rule.required or rule.items for rule in fields.values()
        ):
            raise ValueError("Operation requires the exact scalar contract fields")
        if self.write_action and self.assertions:
            raise ValueError("Write proof is enforced by the destination contract")
        return self


class Definition(MappingPlan[WorkflowStep]):
    trigger: Manual | Webhook | ScheduleTrigger | Gateway = Field(discriminator="type")
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)

    @model_validator(mode="after")
    def validate_gateway(self) -> Self:
        if isinstance(self.trigger, Gateway):
            if len(self.steps) != 1:
                raise ValueError("Gateway requires one operation")
            step = self.steps[0]
            if (
                not isinstance(step.operation, (PaymentLookup, SoapOperation))
                or step.write_action
                or step.when is not None
            ):
                raise ValueError("Gateway requires an unconditional REST or SOAP read")
        return self

    @model_validator(mode="after")
    def validate_schedule_input(self) -> Self:
        if isinstance(self.trigger, ScheduleTrigger):
            for step in self.steps:
                validate_record(
                    self.trigger.event, step.mapping.source_schema, "source"
                )
        return self

    @model_validator(mode="after")
    def validate_write_dependencies(self) -> Self:
        verified = False
        order_references: set[str] = set()
        ledger_orders: dict[str, str] = {}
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
                if step.when is None:
                    ledger_orders[f"steps.{step.id}.output.external_reference"] = (
                        reference.source
                    )
            elif step.write_action == sftp.UPLOAD:
                order = step.mapping.fields["erp_reference"]
                ledger = step.mapping.fields["ledger_reference"]
                if (
                    ledger_orders.get(ledger.source) != order.source
                    or order.transform
                    or ledger.transform
                ):
                    raise ValueError(
                        "Shipment requires matching ERP and accounting references"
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


class GatewayPayment(PaymentInput):
    total_minor: int = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class PaymentOutput(PaymentInput):
    amount_minor: int = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    status: str = Field(min_length=1, max_length=32)


class DryRun(Revision):
    event: dict[str, Any]
    fixtures: dict[
        str,
        PaymentOutput
        | batch.Customer
        | OrderReceipt
        | postgres.Record
        | shipments.Shipment
        | shipments.Listing,
    ] = Field(max_length=100)


class PreviewStep(BaseModel):
    id: str
    status: Literal["passed", "skipped"]
    mapped_input: (
        batch.Customer
        | batch.CustomerKey
        | batch.Partition
        | PaymentInput
        | Order
        | OrderId
        | postgres.Entry
        | postgres.LedgerKey
        | shipments.Shipment
        | shipments.Key
        | shipments.Filter
        | None
    ) = None


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    draft_revision: int
    published_version: int


class Detail(Summary):
    draft: Definition | None


class CheckpointStatus(BaseModel):
    revision: int
    watermark: int
    has_more: bool
    updated_at: datetime


class QuarantinedRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    step_id: str
    source: str
    partition: str
    source_time: int
    source_key: str
    reason: str
    created_at: datetime


class ScheduleStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    workflow_id: UUID
    workflow_version: int
    next_due_at: datetime | None
    last_due_at: datetime | None
    last_decision: Literal["dispatched", "coalesced", "missed", "overlap"] | None


class PublishedSummary(BaseModel):
    id: UUID
    name: str
    version: int
    trigger: Literal["manual", "webhook", "schedule", "gateway"]
    payment_only: bool


class VersionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    workflow_id: UUID
    version: int
    draft_revision: int
    published_at: datetime


class Published(VersionSummary):
    definition: Definition
