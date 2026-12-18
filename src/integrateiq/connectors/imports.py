"""Repeatable writes to the external PostgreSQL demo. Verify before commit."""

from uuid import UUID

import asyncpg

from integrateiq.connectors import batch, postgres, shipments

CUSTOMERS = """
    INSERT INTO accounting.customers AS current
        (organization_id, partition, customer_id, updated_at, name)
    VALUES ($1, $2, $3, $4, $5)
    ON CONFLICT (organization_id, partition, customer_id)
    DO UPDATE SET updated_at=excluded.updated_at, name=excluded.name
    WHERE current.updated_at < excluded.updated_at
"""
SHIPMENTS = """
    INSERT INTO accounting.shipments
        (organization_id, order_id, customer_name, erp_reference, ledger_reference)
    VALUES ($1, $2, $3, $4, $5)
    ON CONFLICT (organization_id, order_id) DO NOTHING
"""


async def apply(target: postgres.Accounting, page: batch.Page) -> None:
    tenant = target.tenant
    # A page may include multiple versions of one customer. Only its newest
    # value can survive the monotonic merge.
    customers = {
        r.value.customer_id: r.value
        for r in page.rows
        if isinstance(r.value, batch.Customer)
    }
    files = {
        r.value.order_id: r.value
        for r in page.rows
        if isinstance(r.value, shipments.Shipment)
    }
    try:
        async with target.transaction(write=True) as conn:
            if customers:
                partition = next(iter(customers.values())).partition
                ids = sorted(customers)
                await conn.executemany(
                    CUSTOMERS,
                    [
                        (
                            tenant,
                            partition,
                            key,
                            customers[key].updated_at,
                            customers[key].name,
                        )
                        for key in ids
                    ],
                )
                rows = await conn.fetch(
                    """SELECT customer_id, updated_at, name FROM accounting.customers
                    WHERE organization_id=$1 AND partition=$2
                    AND customer_id=ANY($3::varchar[])""",
                    tenant,
                    partition,
                    ids,
                )
                if len(rows) != len(ids):
                    raise postgres.Refused
                for key, stamp, name in rows:
                    entry = customers[key]
                    if stamp < entry.updated_at or (
                        stamp == entry.updated_at and name != entry.name
                    ):
                        raise postgres.Refused
            if files:
                expected = {
                    key: (
                        row.customer_name,
                        row.erp_reference,
                        UUID(row.ledger_reference),
                    )
                    for key, row in files.items()
                }
                await conn.executemany(
                    SHIPMENTS, [(tenant, key, *expected[key]) for key in sorted(files)]
                )
                rows = await conn.fetch(
                    """SELECT order_id, customer_name, erp_reference, ledger_reference
                    FROM accounting.shipments WHERE organization_id=$1
                    AND order_id=ANY($2::varchar[])""",
                    tenant,
                    list(files),
                )
                if {row[0]: tuple(row[1:]) for row in rows} != expected:
                    raise postgres.Refused
    except asyncpg.PostgresError, asyncpg.InterfaceError:
        raise OSError("Import transaction unavailable") from None
