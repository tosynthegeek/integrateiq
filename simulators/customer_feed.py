"""Local immutable customer versions with a bounded keyset feed."""

import sqlite3
from contextlib import closing
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query

from integrateiq.connectors.batch import Customer, Identifier, Timestamp

DATABASE = "/app/.local/storage/customers.db"
router = APIRouter()
Tenant = Annotated[UUID, Header(alias="X-Organization-ID")]

with closing(sqlite3.connect(DATABASE)) as db, db:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS changes(
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant TEXT NOT NULL, partition TEXT NOT NULL,
        customer_id TEXT NOT NULL, updated_at INTEGER NOT NULL, name TEXT NOT NULL,
        UNIQUE(tenant,partition,updated_at,customer_id)
    );
    CREATE INDEX IF NOT EXISTS latest_change ON changes(tenant,partition,seq);
    """)


@router.put("/customers/{partition}/{customer_id}/{updated_at}")
def put(
    partition: Identifier,
    customer_id: Identifier,
    updated_at: Timestamp,
    row: Customer,
    tenant: Tenant,
    idempotency_key: Annotated[UUID, Header()],
) -> Customer:
    if (partition, customer_id, updated_at) != (
        row.partition,
        row.customer_id,
        row.updated_at,
    ):
        raise HTTPException(409)
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.execute(
            """INSERT INTO changes(tenant,partition,customer_id,updated_at,name)
            VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (str(tenant), partition, customer_id, updated_at, row.name),
        )
        existing = db.execute(
            """SELECT name FROM changes WHERE tenant=? AND partition=?
            AND customer_id=? AND updated_at=?""",
            (str(tenant), partition, customer_id, updated_at),
        ).fetchone()
        if existing != (row.name,):
            raise HTTPException(409)
    return row


@router.get("/customers/{partition}/{customer_id}/{updated_at}")
def lookup(
    partition: Identifier,
    customer_id: Identifier,
    updated_at: Timestamp,
    tenant: Tenant,
) -> Customer:
    with closing(sqlite3.connect(DATABASE)) as db:
        row = db.execute(
            """SELECT name FROM changes WHERE tenant=? AND partition=?
            AND customer_id=? AND updated_at=?""",
            (str(tenant), partition, customer_id, updated_at),
        ).fetchone()
    if not row:
        raise HTTPException(404)
    return Customer(
        partition=partition, customer_id=customer_id, updated_at=updated_at, name=row[0]
    )


@router.get("/customers/{partition}")
def page(
    partition: Identifier,
    tenant: Tenant,
    after_time: Annotated[int, Query(ge=0, le=253402300799)],
    after_id: Annotated[str, Query(max_length=64)],
    limit: Annotated[int, Query(ge=1, le=50)],
    snapshot: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None,
) -> dict[str, Any]:
    with closing(sqlite3.connect(DATABASE)) as db:
        high = db.execute(
            "SELECT coalesce(max(seq),0) FROM changes WHERE tenant=? AND partition=?",
            (str(tenant), partition),
        ).fetchone()[0]
        if snapshot is None:
            snapshot = high
        if snapshot > high:
            raise HTTPException(409)
        records = db.execute(
            """SELECT updated_at,customer_id,name FROM changes
            WHERE tenant=? AND partition=? AND seq<=? AND (updated_at,customer_id)>(?,?)
            ORDER BY updated_at,customer_id LIMIT ?""",
            (str(tenant), partition, snapshot, after_time, after_id, limit + 1),
        ).fetchall()
    return {
        "snapshot": snapshot,
        "more": len(records) > limit,
        "rows": [
            {
                "customer_id": key,
                "updated_at": stamp,
                "data": {
                    "customer_id": key,
                    "updated_at": stamp,
                    "name": name,
                    "partition": partition,
                },
            }
            for stamp, key, name in records[:limit]
        ],
    }
