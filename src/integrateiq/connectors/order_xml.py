"""SOAP 1.1 document/literal orders. Only packaged v1 contracts are trusted."""

from functools import cache
from pathlib import Path

import lxml.etree as etree
from zeep import Client, Settings
from zeep.exceptions import Error as ZeepError
from zeep.transports import Transport

ERP = "urn:integrateiq:orders:v1"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
CREATE = "CreatePurchaseOrder"
LOOKUP = "GetPurchaseOrder"
MAX_XML = 16 * 1024
CONTRACTS = Path(__file__).with_name("contracts")
BASE = str(CONTRACTS.resolve()) + "/"


class InvalidMessage(ValueError):
    pass


class Fault(Exception):
    """Only known application codes cross the adapter boundary."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class OfflineTransport(Transport):
    def load(self, url: str) -> bytes:
        if url not in {BASE + "orders-v1.wsdl", BASE + "orders-v1.xsd"}:
            raise InvalidMessage("Unapproved contract")
        return (CONTRACTS / url.rsplit("/", 1)[1]).read_bytes()


@cache
def _client() -> Client:
    settings = Settings()
    settings.forbid_dtd = True
    settings.forbid_external = True
    return Client(
        BASE + "orders-v1.wsdl",
        transport=OfflineTransport(),
        settings=settings,
    )


@cache
def _schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.fromstring((CONTRACTS / "orders-v1.xsd").read_bytes()))


def _validate(element: etree._Element, name: str) -> None:
    if element.tag != f"{{{ERP}}}{name}" or not _schema().validate(element):
        raise InvalidMessage("Order schema mismatch")


def request(action: str, fields: dict[str, str]) -> bytes:
    if action not in (CREATE, LOOKUP):
        raise InvalidMessage("Unsupported operation")
    try:
        client = _client()
        envelope = client.create_message(client.service, action, **fields)
        _validate(envelope[0][0], action)
        return etree.tostring(envelope, encoding="utf-8", xml_declaration=True)
    except ZeepError, ValueError, TypeError, etree.LxmlError, ArithmeticError:
        raise InvalidMessage("Invalid order") from None


def _envelope() -> tuple[etree._Element, etree._Element]:
    root = etree.Element(f"{{{SOAP}}}Envelope", nsmap={"soap": SOAP, "erp": ERP})
    return root, etree.SubElement(root, f"{{{SOAP}}}Body")


def response(action: str, fields: dict[str, str]) -> bytes:
    root, body = _envelope()
    name = action + "Response"
    result = etree.SubElement(body, f"{{{ERP}}}{name}")
    for key, value in fields.items():
        etree.SubElement(result, f"{{{ERP}}}{key}").text = value
    _validate(result, name)
    return etree.tostring(root, encoding="utf-8")


def fault(code: str) -> bytes:
    root, body = _envelope()
    item = etree.SubElement(body, f"{{{SOAP}}}Fault")
    etree.SubElement(item, "faultcode").text = "soap:Client"
    etree.SubElement(item, "faultstring").text = "Order request refused"
    detail = etree.SubElement(item, "detail")
    etree.SubElement(detail, f"{{{ERP}}}Code").text = code
    return etree.tostring(root, encoding="utf-8")


def _fault(element: etree._Element) -> Fault:
    if [child.tag for child in element] == ["faultcode", "faultstring", "detail"]:
        prefix, _, local = (element[0].text or "").partition(":")
        detail = element[2]
        if (
            local == "Client"
            and element[0].nsmap.get(prefix) == SOAP
            and len(element[0]) == len(element[1]) == 0
            and bool((element[1].text or "").strip())
            and len(detail) == 1
            and len(detail[0]) == 0
            and detail[0].tag == f"{{{ERP}}}Code"
            and detail[0].text
            in {"InvalidOrder", "OrderConflict", "OrderNotFound", "SchemaMismatch"}
        ):
            return Fault(str(detail[0].text))
    return Fault("UnknownFault")


def parse(raw: bytes, name: str) -> dict[str, str]:
    if not raw or len(raw) > MAX_XML or b"<!DOCTYPE" in raw or b"\x00" in raw:
        raise InvalidMessage("Unsafe or oversized XML")
    parser = etree.XMLParser(
        encoding="utf-8",
        resolve_entities=False,
        load_dtd=False,
        no_network=True,
        huge_tree=False,
        recover=False,
        remove_comments=True,
        remove_pis=True,
    )
    try:
        root = etree.fromstring(raw, parser)
    except etree.XMLSyntaxError:
        raise InvalidMessage("Malformed XML") from None
    if (
        root.getroottree().docinfo.doctype
        or root.tag != f"{{{SOAP}}}Envelope"
        or len(root) != 1
        or root[0].tag != f"{{{SOAP}}}Body"
        or len(root[0]) != 1
        or any(
            node.attrib
            or (node.tail or "").strip()
            or (len(node) and (node.text or "").strip())
            for node in root.iter()
        )
    ):
        raise InvalidMessage("Invalid envelope")
    payload = root[0][0]
    if payload.tag == f"{{{SOAP}}}Fault" and name.endswith("Response"):
        raise _fault(payload)
    _validate(payload, name)
    return {etree.QName(child).localname: child.text or "" for child in payload}
