"""Pinned ERP v1 client. Zeep renders requests, HTTPX handles bounded I/O."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

from integrateiq.connectors import http
from integrateiq.connectors import order_xml as xml
from integrateiq.core.config import Settings


class NotConnected(OSError):
    """The connection failed before transmission."""


class OrderId(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    PurchaseOrderID: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class Order(OrderId):
    CustomerName: str = Field(min_length=1, max_length=120, pattern=r"\S")
    Amount: str = Field(pattern=r"^(0|[1-9][0-9]{0,15})[.][0-9]{2}$")
    CurrencyCode: Literal["USD"]

    def canonical(self) -> bytes:
        return self.model_dump_json().encode()


class OrderReceipt(Order):
    Reference: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")

    def content(self) -> bytes:
        return self.model_dump_json(exclude={"Reference"}).encode()


@dataclass
class Orders:
    config: http.HttpConfig
    tenant: UUID
    settings: Settings
    status: int | None = None

    async def call(
        self, action: str, body: bytes, trace_id: UUID, key: UUID | None = None
    ) -> OrderReceipt:
        self.status = None
        if action not in (xml.CREATE, xml.LOOKUP) or (action == xml.CREATE and not key):
            raise xml.InvalidMessage("Invalid SOAP operation or missing write key")
        xml.parse(body, action)
        try:
            async with http.request(
                self.config,
                self.tenant,
                self.settings,
                "/orders",
                trace_id,
                body=body,
                action=f"{xml.ERP}/{action}",
                operation_key=key,
            ) as response:
                self.status = response.status_code
                if self.status in {408, 429, 502, 503, 504}:
                    raise OSError("Transient SOAP failure")
                if (
                    self.status not in {200, 500}
                    or response.headers.get("content-encoding", "identity").lower()
                    != "identity"
                    or response.headers.get("content-type", "")
                    .partition(";")[0]
                    .strip()
                    .lower()
                    != "text/xml"
                ):
                    raise xml.InvalidMessage("Unexpected SOAP response")
                data = bytearray()
                async for part in response.aiter_bytes():
                    if len(data) + len(part) > xml.MAX_XML:
                        raise xml.InvalidMessage("Oversized SOAP response")
                    data.extend(part)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
            raise NotConnected("SOAP connection failed") from error
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise OSError("SOAP transport failed") from error
        try:
            fields = xml.parse(bytes(data), action + "Response")
        except xml.Fault:
            if self.status != 500:
                raise xml.InvalidMessage("Invalid SOAP fault status") from None
            raise
        if self.status != 200:
            raise xml.InvalidMessage("Invalid SOAP status")
        return OrderReceipt.model_validate(fields)
