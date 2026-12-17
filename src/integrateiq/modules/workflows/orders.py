"""Shared order mapping and business checks for previews and live execution."""

from typing import Any

from integrateiq.connectors import order_xml as xml
from integrateiq.connectors.soap import Order, OrderId, OrderReceipt
from integrateiq.modules.mapping import MappingError, check_output, prepare
from integrateiq.modules.workflows.schemas import SoapOperation, WorkflowStep

type Record = dict[str, Any]


def prepare_order(
    step: WorkflowStep, event: Record, outputs: dict[str, Record]
) -> tuple[OrderId, bytes] | None:
    assert isinstance(step.operation, SoapOperation)
    fields = prepare(step, event, outputs)
    if fields is None:
        return None
    create = step.operation.action == xml.CREATE
    try:
        model = (
            Order.model_validate(fields) if create else OrderId.model_validate(fields)
        )
        body = xml.request(step.operation.action, model.model_dump())
    except ValueError:
        raise MappingError("invalid_order", step.id) from None
    if model.PurchaseOrderID != event.get("order_id"):
        raise MappingError("order_id_mismatch", step.id)
    if isinstance(model, Order):
        total = event.get("total_minor")
        paid = any(
            item.get("status") == "paid"
            and item.get("payment_id") == event.get("payment_id")
            and item.get("amount_minor") == total
            and item.get("currency") == model.CurrencyCode
            for item in outputs.values()
        )
        if (
            not paid
            or type(total) is not int
            or model.Amount != f"{total // 100}.{total % 100:02d}"
        ):
            raise MappingError("order_payment_mismatch", step.id)
    return model, body


def verify_lookup(
    step: WorkflowStep, event: Record, outputs: dict[str, Record], receipt: OrderReceipt
) -> Record:
    if receipt.PurchaseOrderID != event.get("order_id"):
        raise MappingError("order_id_mismatch", step.id)
    result = receipt.model_dump()
    check_output(step, event, outputs, result)
    return result
