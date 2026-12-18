"""Apply the same accounting contract in preview and in the worker."""

from typing import Any

from integrateiq.connectors.postgres import Entry, LedgerKey, Record
from integrateiq.modules.mapping import MappingError, check_output, prepare
from integrateiq.modules.workflows.schemas import WorkflowStep

type Data = dict[str, Any]


def prepare_ledger(
    step: WorkflowStep, event: Data, outputs: dict[str, Data]
) -> LedgerKey | None:
    fields = prepare(step, event, outputs)
    if fields is None:
        return None
    try:
        model = (
            Entry.model_validate(fields)
            if step.write_action
            else LedgerKey.model_validate(fields)
        )
    except ValueError:
        raise MappingError("invalid_ledger_entry", step.id) from None
    if model.order_id != event.get("order_id"):
        raise MappingError("order_id_mismatch", step.id)
    if isinstance(model, Entry):
        # Publication restricts this path to a preceding unconditional ERP create.
        order_step = step.mapping.fields["erp_reference"].source.split(".")[1]
        if (
            type(event.get("total_minor")) is not int
            or model.amount_minor != event["total_minor"]
            or model.currency != event.get("currency")
            or model.payment_id != event.get("payment_id")
            or model.erp_reference
            != outputs.get(order_step, {}).get("external_reference")
        ):
            raise MappingError("ledger_order_mismatch", step.id)
    return model


def verify_ledger(
    step: WorkflowStep, event: Data, outputs: dict[str, Data], record: Record
) -> Data:
    if record.order_id != event.get("order_id"):
        raise MappingError("order_id_mismatch", step.id)
    result = record.model_dump(mode="json")
    check_output(step, event, outputs, result)
    return result
