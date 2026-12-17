"""Exercise the real local payment simulator from the API container."""

import asyncio
import json
from uuid import uuid4

import httpx

from integrateiq.connectors.http import HttpConfig, health_check
from integrateiq.connectors.rest import get_payment
from integrateiq.core.config import Settings


async def main() -> None:
    origin = "http://payment-rest:8080"
    config = HttpConfig(name="Payment simulator", base_url=origin)
    result = await health_check(config, uuid4(), Settings())
    assert result.healthy, result.reason

    async with httpx.AsyncClient(base_url=origin, trust_env=False) as client:
        for payment_id, status in [("pay-001", "paid"), ("pay-002", "pending")]:
            response = await get_payment(
                config, uuid4(), Settings(), payment_id, uuid4()
            )
            assert response.status == 200
            assert json.loads(response.body) == {
                "payment_id": payment_id,
                "amount_minor": 12500,
                "currency": "USD",
                "status": status,
            }
        assert (await client.get("/payments/missing")).status_code == 404
        assert (await client.post("/payments/pay-001")).status_code == 405
    print("Payment simulator passed health, lookup and read-only checks")


if __name__ == "__main__":
    asyncio.run(main())
