"""Check key provisioning, listing and a round trip in the API container."""

import asyncio
from uuid import uuid4

from integrateiq.connectors.sftp import Logistics, SftpConfig
from integrateiq.connectors.shipments import Filter, Shipment
from integrateiq.core.config import Settings
from integrateiq.modules.identity.seed import demo_id


async def main() -> None:
    config = SftpConfig(
        protocol="sftp", name="Logistics", target="shipments", secret_ref="logistics"
    )
    partner = Logistics(config, demo_id("north"), Settings())
    assert (await partner.health_check()).healthy
    row = Shipment(
        order_id=uuid4().hex,
        customer_name="A, B & Co",
        erp_reference="erp-42",
        ledger_reference=str(uuid4()),
    )
    assert await partner.upload(row) == row
    assert await partner.upload(row) == row
    assert await partner.download(row) == row
    assert (await partner.list_files(Filter(prefix=row.order_id))).files == [
        row.filename
    ]
    print("SFTP host key, upload, verification, download and listing passed")


if __name__ == "__main__":
    asyncio.run(main())
