"""Synthetic read-only payments and a separate customer change feed."""

import asyncio
import re
from collections import OrderedDict

from customer_feed import router
from fastapi import FastAPI, HTTPException

app = FastAPI(title="Demo payment service", docs_url=None, redoc_url=None)
app.include_router(router)
# Only reserved synthetic workload IDs can request one retry or a fixed delay.
seen: OrderedDict[str, None] = OrderedDict()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ready"}


@app.get("/payments/{payment_id}")
async def payment(payment_id: str) -> dict[str, str | int]:
    load = re.fullmatch(r"bench-(fast|slow)-(ok|retry)-[0-9a-f]{32}", payment_id)
    if load:
        if load[1] == "slow":
            await asyncio.sleep(0.1)
        if load[2] == "retry" and payment_id not in seen:
            seen[payment_id] = None
            if len(seen) > 10000:
                seen.popitem(last=False)
            raise HTTPException(429, "Synthetic throttle", headers={"Retry-After": "1"})
    elif payment_id not in {"pay-001", "pay-002"}:
        raise HTTPException(status_code=404, detail="Payment not found")
    return {
        "payment_id": payment_id,
        "amount_minor": 12500,
        "currency": "USD",
        "status": "paid" if load or payment_id == "pay-001" else "pending",
    }
