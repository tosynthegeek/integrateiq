"""Check the installed wheel and local ERP from the API container."""

import asyncio
from uuid import uuid4

from integrateiq.connectors import order_xml as xml
from integrateiq.connectors.http import HttpConfig, health_check
from integrateiq.connectors.soap import Orders
from integrateiq.core.config import Settings


async def main() -> None:
    config = HttpConfig(protocol="soap", name="ERP", base_url="http://erp-soap:8080")
    settings, tenant = Settings(), uuid4()
    assert (await health_check(config, tenant, settings)).healthy
    orders = Orders(config, tenant, settings)
    identity = {"PurchaseOrderID": f"SMOKE-{uuid4().hex}"}
    fields = {
        **identity,
        "CustomerName": "A & B",
        "Amount": "125.00",
        "CurrencyCode": "USD",
    }
    created = await orders.call(
        xml.CREATE, xml.request(xml.CREATE, fields), uuid4(), uuid4()
    )
    found = await orders.call(xml.LOOKUP, xml.request(xml.LOOKUP, identity), uuid4())
    assert created == found
    assert found.model_dump(exclude={"Reference"}) == fields
    print("ERP simulator passed health, creation and lookup checks")


if __name__ == "__main__":
    asyncio.run(main())
