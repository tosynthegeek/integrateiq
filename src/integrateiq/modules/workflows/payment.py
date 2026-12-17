"""Payment invariants shared by workflow previews and live reads."""

from typing import Any

from pydantic import ValidationError

from integrateiq.modules.mapping import MappingError, check_output, prepare
from integrateiq.modules.workflows.schemas import (
    PaymentInput,
    PaymentOutput,
    WorkflowStep,
)

type Record = dict[str, Any]


class PaymentMismatch(MappingError):
    def __init__(self, reason: str) -> None:
        super().__init__("assertion", reason)


def prepare_payment(
    step: WorkflowStep, event: Record, outputs: dict[str, Record]
) -> PaymentInput | None:
    mapped = prepare(step, event, outputs)
    if mapped is None:
        return None
    try:
        payment = PaymentInput.model_validate(mapped)
    except ValidationError:
        raise MappingError("invalid_payment_id", step.id) from None
    if payment.payment_id != event.get("payment_id"):
        raise MappingError("payment_id_mismatch", step.id)
    if type(event.get("total_minor")) is not int or event["total_minor"] < 0:
        raise MappingError("invalid_total", step.id)
    if not isinstance(event.get("currency"), str):
        raise MappingError("invalid_currency", step.id)
    return payment


def verify_payment(
    step: WorkflowStep,
    event: Record,
    outputs: dict[str, Record],
    payment: PaymentOutput,
) -> Record:
    # A workflow may add assertions but cannot weaken these checks.
    if payment.payment_id != event["payment_id"]:
        raise PaymentMismatch("payment_id_mismatch")
    if payment.status != "paid":
        raise PaymentMismatch("payment_not_paid")
    if payment.amount_minor != event["total_minor"]:
        raise PaymentMismatch("amount_mismatch")
    if payment.currency != event["currency"]:
        raise PaymentMismatch("currency_mismatch")
    output = payment.model_dump()
    check_output(step, event, outputs, output)
    return output
