"""Exercise the accounting connection from the installed API image."""

import asyncio
from uuid import uuid4

from integrateiq.connectors.postgres import Accounting, Entry, PostgresConfig
from integrateiq.core.config import Settings
from integrateiq.modules.identity.seed import demo_id


async def main() -> None:
    cfg = PostgresConfig(
        protocol="postgresql", target="accounting", name="Ledger", secret_ref="ledger"
    )
    db = Accounting(cfg, demo_id("north"), Settings())
    assert (await db.health_check()).healthy
    entry = Entry(
        order_id=uuid4().hex,
        payment_id="pay-001",
        amount_minor=12500,
        currency="USD",
        erp_reference="smoke",
    )
    saved = await db.upsert(entry, uuid4())
    assert await db.upsert(entry, uuid4()) == await db.lookup(entry) == saved
    print("Accounting health, idempotent insert and lookup passed")


if __name__ == "__main__":
    asyncio.run(main())
