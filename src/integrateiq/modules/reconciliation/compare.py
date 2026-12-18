"""Pure comparisons. Persist timestamps and digests, never names or file bodies."""

from dataclasses import dataclass
from typing import Any
from unicodedata import normalize

from integrateiq.connectors.batch import Customer
from integrateiq.modules.reconciliation.schemas import Report


@dataclass(frozen=True)
class Difference:
    key: str
    kind: str
    evidence: dict[str, Any]


def customer(
    rule: Report, expected: Customer, observed: list[Customer] | None
) -> Difference | None:
    key = expected.customer_id
    evidence: dict[str, Any] = {"expected_at": expected.updated_at}
    if observed is None or any(
        (row.partition, row.customer_id) != (expected.partition, key)
        for row in observed
    ):
        return Difference(
            key, "unverifiable", {**evidence, "reason": "target_unavailable"}
        )
    evidence["source_digest"] = expected.digest
    if not observed:
        return Difference(key, "missing", {**evidence, "observed_count": 0})
    if len(observed) > 1:
        return Difference(key, "duplicate", {**evidence, "observed_at_least": 2})
    actual = observed[0]
    evidence["observed_at"] = actual.updated_at
    evidence["observed_digest"] = actual.digest
    delta = expected.updated_at - actual.updated_at
    if delta > rule.tolerance_seconds:
        return Difference(key, "late", evidence)
    fields = []
    if -delta > rule.tolerance_seconds:
        fields.append("updated_at")
    if rule.compare_name and normalize("NFC", expected.name) != normalize(
        "NFC", actual.name
    ):
        fields.append("name")
    if fields:
        return Difference(key, "mismatch", {**evidence, "fields": fields})
    return None


def shipment(
    key: str, digest: str, observed: dict[str, str | None], execution_id: str
) -> Difference | None:
    evidence = {"execution_id": execution_id, "expected_sha256": digest}
    if key not in observed:
        return Difference(
            key, "unverifiable", {**evidence, "reason": "file_unreadable"}
        )
    actual = observed[key]
    if actual is None:
        return Difference(key, "missing", evidence)
    if actual != digest:
        return Difference(key, "mismatch", {**evidence, "observed_sha256": actual})
    return None
