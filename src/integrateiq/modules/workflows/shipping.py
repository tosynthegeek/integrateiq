"""Shipment mapping and evidence checks shared by dry runs and the worker."""

from typing import Any

from integrateiq.connectors.shipments import Filter, Key, Listing, Shipment
from integrateiq.modules.mapping import MappingError, check_output, prepare
from integrateiq.modules.workflows.schemas import WorkflowStep

type Data = dict[str, Any]


def prepare_shipment(
    step: WorkflowStep, event: Data, outputs: dict[str, Data]
) -> Key | Filter | None:
    fields = prepare(step, event, outputs)
    if fields is None:
        return None
    try:
        if step.operation.type == "sftp_list":
            return Filter.model_validate(fields)
        model = (
            Shipment.model_validate(fields)
            if step.write_action
            else Key.model_validate(fields)
        )
    except ValueError:
        raise MappingError("invalid_shipment", step.id) from None
    if model.order_id != event.get("order_id"):
        raise MappingError("order_id_mismatch", step.id)
    if isinstance(model, Shipment):
        customer = event.get("customer")
        name = customer.get("name") if isinstance(customer, dict) else None
        if not isinstance(name, str) or name.strip() != model.customer_name:
            raise MappingError("shipment_order_mismatch", step.id)
        for field in ("erp_reference", "ledger_reference"):
            source = step.mapping.fields[field].source.split(".")[1]
            if fields[field] != outputs.get(source, {}).get("external_reference"):
                raise MappingError("shipment_order_mismatch", step.id)
    return model


def verify_shipment(
    step: WorkflowStep,
    event: Data,
    outputs: dict[str, Data],
    query: Key | Filter,
    result: Listing | Shipment,
) -> Data:
    if isinstance(query, Filter) and isinstance(result, Listing):
        if not all(
            name.startswith("shipment-" + query.prefix) for name in result.files
        ):
            raise MappingError("shipment_prefix_mismatch", step.id)
    elif isinstance(query, Key) and isinstance(result, Shipment):
        if result.order_id != query.order_id:
            raise MappingError("order_id_mismatch", step.id)
    else:
        raise MappingError("invalid_shipment", step.id)
    data = result.model_dump(mode="json")
    if isinstance(result, Shipment):
        data["sha256"] = result.digest
    check_output(step, event, outputs, data)
    return data
