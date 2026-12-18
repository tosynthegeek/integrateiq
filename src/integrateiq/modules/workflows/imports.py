"""Offline mapping for the customer and shipment operations."""

from typing import Any

from integrateiq.connectors.batch import Customer, Partition
from integrateiq.modules.mapping import MappingError, prepare
from integrateiq.modules.workflows.schemas import CustomerPut, WorkflowStep


def prepare_input(
    step: WorkflowStep, event: dict[str, Any], outputs: dict[str, dict[str, Any]]
) -> Partition | None:
    fields = prepare(step, event, outputs)
    if fields is None:
        return None
    try:
        if isinstance(step.operation, CustomerPut):
            return Customer.model_validate(fields)
        return Partition.model_validate(fields)
    except ValueError:
        raise MappingError("invalid_import_input", step.id) from None
