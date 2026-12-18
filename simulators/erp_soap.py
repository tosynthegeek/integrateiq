"""Local-only ERP. The simulator commits independently of the workflow database."""

import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID, uuid4

from integrateiq.connectors import order_xml as xml
from integrateiq.connectors.soap import Order, OrderId

DATABASE = "/app/.local/storage/orders.db"


def process(
    tenant: str, action: str, fields: dict[str, str], key: str | None
) -> tuple[int, bytes] | None:
    order_id = fields["PurchaseOrderID"]
    create = action == xml.CREATE
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.execute(
            """INSERT INTO requests (tenant, order_id, creates, lookups)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (tenant, order_id) DO UPDATE SET
               creates = creates + excluded.creates,
               lookups = lookups + excluded.lookups""",
            (tenant, order_id, create, not create),
        )
        content, reference = db.execute(
            "SELECT content, reference FROM requests WHERE tenant=? AND order_id=?",
            (tenant, order_id),
        ).fetchone()
        if create:
            # Simulate a partner requiring a field absent from the pinned v1 schema.
            if order_id.startswith("SCHEMA-") and not fields.get("CostCenter"):
                return 500, xml.fault("SchemaMismatch")
            if order_id.startswith("REJECT-"):
                return 500, xml.fault("InvalidOrder")
            if content and json.loads(content) != fields:
                return 500, xml.fault("OrderConflict")
            if not content:
                reference = uuid4().hex
                try:
                    db.execute(
                        """UPDATE requests SET content=?, reference=?, operation_key=?
                           WHERE tenant=? AND order_id=?""",
                        (json.dumps(fields), reference, key, tenant, order_id),
                    )
                except sqlite3.IntegrityError:
                    return 500, xml.fault("OrderConflict")
                if order_id.startswith("DROP-"):
                    return None
        elif not content:
            return 500, xml.fault("OrderNotFound")
        else:
            fields = json.loads(content)
        return 200, xml.response(action, {**fields, "Reference": reference})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def reply(self, status: int, data: bytes, media: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def tenant(self) -> str:
        return str(UUID(self.headers.get("X-Organization-ID", "")))

    def do_GET(self) -> None:
        if self.path == "/health":
            return self.reply(200, b'{"ok":true}')
        if not self.path.startswith("/stats/"):
            return self.reply(404, b"{}")
        try:
            tenant = self.tenant()
            order_id = OrderId(PurchaseOrderID=self.path[7:]).PurchaseOrderID
        except ValueError:
            return self.reply(400, b"{}")
        with closing(sqlite3.connect(DATABASE)) as db:
            row = db.execute(
                """SELECT creates, lookups, reference IS NOT NULL FROM requests
                   WHERE tenant=? AND order_id=?""",
                (tenant, order_id),
            ).fetchone()
        creates, lookups, orders = row or (0, 0, 0)
        self.reply(
            200,
            json.dumps(dict(creates=creates, lookups=lookups, orders=orders)).encode(),
        )

    def do_POST(self) -> None:
        if self.path != "/orders":
            return self.reply(404, b"{}")
        try:
            tenant = self.tenant()
            size = int(self.headers.get("Content-Length", "0"))
            if (
                not 0 < size <= xml.MAX_XML
                or self.headers.get_content_type() != "text/xml"
            ):
                raise ValueError
            actions = {f'"{xml.ERP}/{name}"': name for name in (xml.CREATE, xml.LOOKUP)}
            action = actions[self.headers.get("SOAPAction", "")]
            fields = xml.parse(self.rfile.read(size), action)
            key = None
            if action == xml.CREATE:
                Order.model_validate(fields)
                key = str(UUID(self.headers.get("Idempotency-Key", "")))
        except KeyError, ValueError:
            return self.reply(500, xml.fault("InvalidOrder"), "text/xml")
        data = process(tenant, action, fields, key)
        if data is None:
            # The order is durable. Drop the socket before sending even the status line.
            self.close_connection = True
            return
        self.reply(*data, "text/xml")


if __name__ == "__main__":
    with closing(sqlite3.connect(DATABASE)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS requests (
            tenant TEXT, order_id TEXT, creates INTEGER, lookups INTEGER,
            content TEXT, reference TEXT, operation_key TEXT,
            PRIMARY KEY (tenant, order_id), UNIQUE (tenant, operation_key))""")
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
