"""Offline mapping for the customer and shipment operations."""

from typing import Any

from integrateiq.connectors.batch import Customer, CustomerKey, Partition
from integrateiq.modules.mapping import MappingError, check_output, prepare
from integrateiq.modules.workflows.schemas import (
    CustomerPut,
    ReportLookup,
    WorkflowStep,
)


def prepare_input(
    step: WorkflowStep, event: dict[str, Any], outputs: dict[str, dict[str, Any]]
) -> Partition | None:
    fields = prepare(step, event, outputs)
    if fields is None:
        return None
    try:
        if isinstance(step.operation, CustomerPut):
            return Customer.model_validate(fields)
        if isinstance(step.operation, ReportLookup):
            return CustomerKey.model_validate(fields)
        return Partition.model_validate(fields)
    except ValueError:
        raise MappingError("invalid_import_input", step.id) from None


def verify_report(
    step: WorkflowStep,
    event: dict[str, Any],
    outputs: dict[str, dict[str, Any]],
    key: CustomerKey,
    row: Customer,
) -> dict[str, Any]:
    if (row.partition, row.customer_id) != (key.partition, key.customer_id):
        raise MappingError("report_key_mismatch", step.id)
    data = row.model_dump()
    check_output(step, event, outputs, data)
    return data
