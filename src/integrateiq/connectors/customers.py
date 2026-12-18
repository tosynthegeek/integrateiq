"""The approved customer change feed and immutable version PUT operation."""

from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from integrateiq.connectors import batch, http
from integrateiq.core.config import Settings
from integrateiq.modules.triggers.inputs import decode

PUT = "customer.put"
DESTINATION = uuid5(NAMESPACE_URL, "local:payment-rest/customers")


class Refused(Exception):
    pass


class Change(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    customer_id: batch.Identifier
    updated_at: batch.Timestamp
    data: Any


class Envelope(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    snapshot: int = Field(ge=0, le=2**63 - 1)
    more: bool
    rows: list[Change] = Field(max_length=50)


def parse(data: dict[str, Any], partition: str, window: batch.Window) -> batch.Page:
    envelope = Envelope.model_validate(data)
    rows = []
    for item in envelope.rows:
        try:
            customer = batch.Customer.model_validate(item.data)
        except ValidationError:
            customer = None
        if customer and (
            customer.partition,
            customer.customer_id,
            customer.updated_at,
        ) != (partition, item.customer_id, item.updated_at):
            raise ValueError("Customer key mismatch")
        rows.append(batch.Row((item.updated_at, item.customer_id), customer))
    page = batch.Page(rows, envelope.snapshot, envelope.more)
    page.validate(window)
    return page


@dataclass(frozen=True)
class Customers:
    config: http.HttpConfig
    tenant: UUID
    settings: Settings

    async def _call(
        self,
        path: str,
        trace: UUID,
        *,
        params: dict[str, str] | None = None,
        body: bytes | None = None,
        operation_key: UUID | None = None,
    ) -> dict[str, Any]:
        if (
            self.config.protocol != "rest"
            or self.config.base_url not in http.LOCAL_ORIGINS
        ):
            raise http.TargetDenied
        try:
            async with http.request(
                self.config,
                self.tenant,
                self.settings,
                path,
                trace,
                params=params,
                body=body,
                operation_key=operation_key,
            ) as response:
                if response.status_code in (408, 429, 500, 502, 503, 504):
                    raise OSError("Customer service unavailable")
                if response.status_code in (400, 401, 403, 404, 405, 409, 422):
                    raise Refused
                if response.status_code != 200:
                    # An unexpected reply cannot prove a PUT had no effect.
                    raise ValueError("Unexpected customer response")
                if (
                    response.headers.get("content-encoding", "identity") != "identity"
                    or response.headers.get("content-type", "").split(";")[0]
                    != "application/json"
                ):
                    raise ValueError("Invalid response format")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > 65536:
                        raise ValueError("Oversized page")
                    data.extend(chunk)
                return decode(bytes(data))
        except httpx.HTTPError:
            raise OSError("Customer request failed") from None

    async def page(
        self, partition: batch.Partition, window: batch.Window, trace: UUID
    ) -> batch.Page:
        params = {
            "after_time": str(window.after[0]),
            "after_id": window.after[1],
            "limit": str(window.limit),
        }
        if window.snapshot is not None:
            params["snapshot"] = str(window.snapshot)
        data = await self._call(
            "/customers/" + partition.partition, trace, params=params
        )
        return parse(data, partition.partition, window)

    async def put(self, row: batch.Customer, key: UUID, trace: UUID) -> batch.Customer:
        data = await self._call(
            "/customers/" + row.key, trace, body=row.canonical(), operation_key=key
        )
        return batch.Customer.model_validate(data)

    async def lookup(self, row: batch.Customer, trace: UUID) -> batch.Customer:
        return batch.Customer.model_validate(
            await self._call("/customers/" + row.key, trace)
        )
