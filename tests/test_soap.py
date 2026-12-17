from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest

from integrateiq.connectors import http
from integrateiq.connectors import order_xml as xml
from integrateiq.connectors.soap import Orders
from integrateiq.core.config import Settings
from integrateiq.modules.executions import writes
from integrateiq.modules.executions.effects import Intent
from integrateiq.modules.executions.orders import Destination

ERP = "http://127.0.0.1:18081"
ORDER = {
    "PurchaseOrderID": "PO-42",
    "CustomerName": "A & B <West>",
    "Amount": "125.00",
    "CurrencyCode": "USD",
}
RECEIPT = {**ORDER, "Reference": "ref-42"}


def client() -> Orders:
    return Orders(
        http.HttpConfig(protocol="soap", name="ERP", base_url=ERP),
        uuid4(),
        Settings(app_env="test", soap_allowed_origins=[ERP]),
    )


def test_approved_contract_round_trip() -> None:
    body = xml.request(xml.CREATE, ORDER)
    assert b"A &amp; B &lt;West&gt;" in body
    assert xml.parse(body, xml.CREATE) == ORDER
    assert (
        xml.parse(xml.response(xml.CREATE, RECEIPT), xml.CREATE + "Response") == RECEIPT
    )
    with pytest.raises(xml.InvalidMessage):
        xml.request("DeletePurchaseOrder", ORDER)
    for url in (
        "https://example.org/schema.xsd",
        "file:///tmp/other.xsd",
        xml.BASE + "extra.xsd",
    ):
        with pytest.raises(xml.InvalidMessage):
            xml.OfflineTransport().load(url)


@pytest.mark.parametrize(
    "changes",
    [
        {"CurrencyCode": "EUR"},
        {"CustomerName": "a\x01b"},
        {"PurchaseOrderID": "a/b"},
        {"Amount": "12.345"},
        {"extra": "bad"},
    ],
)
def test_invalid_request_fields(changes: dict[str, str]) -> None:
    with pytest.raises(xml.InvalidMessage):
        xml.request(xml.CREATE, {**ORDER, **changes})


def test_rejects_untrusted_envelopes() -> None:
    valid = xml.response(xml.CREATE, RECEIPT)
    for raw in (
        b"",
        valid[:-3],
        b" " * xml.MAX_XML + valid,
        b'<!DOCTYPE doc [<!ENTITY note "test">]>' + valid,
        b'<!DOCTYPE doc SYSTEM "https://example.org/dtd">' + valid,
        valid.replace(xml.ERP.encode(), b"urn:unknown"),
        valid.replace(b"USD", b"EUR"),
        valid.replace(b"<soap:Body>", b"<soap:Header/><soap:Body>"),
        valid.replace(b"</soap:Body>", b"<erp:Extra/></soap:Body>"),
        valid.replace(b"<erp:Amount>", b'<erp:Amount scale="2">'),
        valid.replace(b"125.00", b"1.000"),
        valid.replace(b"CreatePurchaseOrderResponse", b"GetPurchaseOrderResponse"),
    ):
        with pytest.raises(xml.InvalidMessage):
            xml.parse(raw, xml.CREATE + "Response")


def test_faults_only_expose_approved_client_codes() -> None:
    for code in ("InvalidOrder", "OrderConflict", "OrderNotFound"):
        with pytest.raises(xml.Fault, match=code):
            xml.parse(xml.fault(code), xml.CREATE + "Response")
    for body in (
        xml.fault("sensitive fault detail"),
        xml.fault("InvalidOrder").replace(b"soap:Client", b"soap:Server"),
        xml.fault("InvalidOrder").replace(
            b"InvalidOrder", b"<erp:Extra>InvalidOrder</erp:Extra>"
        ),
    ):
        with pytest.raises(xml.Fault) as error:
            xml.parse(body, xml.CREATE + "Response")
        assert str(error.value) == "UnknownFault"


def test_rest_approval_does_not_allow_soap() -> None:
    orders = client()
    settings = Settings(
        app_env="test", rest_allowed_origins=[ERP], soap_allowed_origins=[]
    )
    with pytest.raises(http.TargetDenied):
        http.validate_target(orders.config, orders.tenant, settings)


@pytest.mark.asyncio
async def test_outbound_validation_before_transport() -> None:
    orders = client()
    body = xml.request(xml.CREATE, ORDER)
    with patch.object(http, "request") as request:
        for raw in (body.replace(b"USD", b"EUR"), body[:-5], xml.fault("InvalidOrder")):
            with pytest.raises(xml.InvalidMessage):
                await orders.call(xml.CREATE, raw, uuid4(), uuid4())
        with pytest.raises(xml.InvalidMessage):
            await orders.call(xml.CREATE, body, uuid4())
        request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "data", "media"),
    [
        (200, b"bad", "text/xml"),
        (200, b"x" * (xml.MAX_XML + 1), "text/xml"),
        (200, xml.response(xml.CREATE, RECEIPT), "text/html"),
        (500, xml.response(xml.CREATE, RECEIPT), "text/xml"),
        (200, xml.fault("InvalidOrder"), "text/xml"),
        (500, xml.fault("Other"), "text/xml"),
        (302, b"", "text/xml"),
    ],
)
async def test_uncertain_responses_require_verification(
    status: int, data: bytes, media: str
) -> None:
    orders = client()
    body = xml.request(xml.CREATE, ORDER)
    destination = Destination(orders, body)
    key, trace = uuid4(), uuid4()
    intent = Intent(uuid4(), xml.CREATE, "PO-42", b"order")

    def handle(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST" and str(req.url) == ERP + "/orders"
        assert req.headers["Idempotency-Key"] == str(key)
        assert req.headers["SOAPAction"] == f'"{xml.ERP}/{xml.CREATE}"'
        assert req.headers["traceparent"].split("-")[1] == trace.hex
        return httpx.Response(status, headers={"Content-Type": media}, content=data)

    with patch.object(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        httpx.MockTransport(handle).handle_async_request,
    ):
        assert await destination.send(intent, key, trace) is None
        assert destination.http_status == status


@pytest.mark.asyncio
async def test_only_connect_failure_is_known_not_sent() -> None:
    destination = Destination(client(), xml.request(xml.CREATE, ORDER))
    intent = Intent(uuid4(), xml.CREATE, "PO-42", b"order")
    for error, expected in [
        (httpx.ConnectTimeout("connect"), writes.NotSent),
        (httpx.ReadTimeout("read"), OSError),
    ]:
        with (
            patch.object(
                httpx.AsyncHTTPTransport, "handle_async_request", side_effect=error
            ),
            pytest.raises(expected),
        ):
            await destination.send(intent, uuid4(), uuid4())
