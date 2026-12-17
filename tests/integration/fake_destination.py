"""Append every applied write, including duplicates, outside the platform DB."""

import json
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.executions import writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.progress import StepResult

ORDER = Intent(UUID(int=17), "create_order", "order-42", b'{"amount":12500}')
STEP = StepResult("create_order", 1)


class FakeDestination:
    http_status: int | None = None

    def __init__(self, path: Path) -> None:
        self.path = path
        self.sends: list[UUID] = []
        self.lookups: list[UUID] = []

    def bind(self, intent: Intent) -> writes.Bind:
        async def resolve(_: AsyncSession) -> tuple[Intent, writes.Destination]:
            return intent, self

        return resolve

    @property
    def records(self) -> list[writes.Receipt]:
        if not self.path.exists():
            return []
        return [
            writes.Receipt(key, bytes.fromhex(content), reference)
            for key, content, reference in map(
                json.loads, self.path.read_text().splitlines()
            )
        ]

    async def send(
        self, intent: Intent, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt:
        self.sends.append(operation_key)
        record = [intent.business_key, intent.content.hex(), "PO-" + str(operation_key)]
        with self.path.open("a") as stream:
            print(json.dumps(record), file=stream)
        return self.records[-1]

    async def lookup(
        self, business_key: str, operation_key: UUID, trace_id: UUID
    ) -> writes.Receipt | None:
        self.lookups.append(operation_key)
        matches = [r for r in self.records if r.business_key == business_key]
        return matches[0] if len(matches) == 1 else None
