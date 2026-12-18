"""Synthetic read-only payments and a separate customer change feed."""

from customer_feed import router
from fastapi import FastAPI, HTTPException

app = FastAPI(title="Demo payment service", docs_url=None, redoc_url=None)
app.include_router(router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ready"}


@app.get("/payments/{payment_id}")
async def payment(payment_id: str) -> dict[str, str | int]:
    if payment_id not in {"pay-001", "pay-002"}:
        raise HTTPException(status_code=404, detail="Payment not found")
    return {
        "payment_id": payment_id,
        "amount_minor": 12500,
        "currency": "USD",
        "status": "paid" if payment_id == "pay-001" else "pending",
    }
