"""Read bounded pages of current customers from external PostgreSQL."""

import asyncpg
from pydantic import TypeAdapter, ValidationError

from integrateiq.connectors import batch, postgres

POSITION = TypeAdapter(tuple[batch.Timestamp, batch.Identifier])
# Use the same byte ordering as Python for the approved ASCII identifiers.
# Capture the ceiling and page in one statement snapshot.
SELECT_PAGE = """
    SELECT customer_id, updated_at, name, ceiling
    FROM accounting.customers
    CROSS JOIN (
        SELECT COALESCE($5::bigint, (
            SELECT max(updated_at) FROM accounting.customers
            WHERE organization_id=$1 AND partition=$2
        )) AS ceiling
    ) AS bounds
    WHERE organization_id=$1 AND partition=$2 AND updated_at <= ceiling
      AND (updated_at, customer_id COLLATE "C") > ($3, $4)
    ORDER BY updated_at, customer_id COLLATE "C"
    LIMIT $6
"""


async def lookup(
    db: postgres.Accounting, key: batch.CustomerKey
) -> batch.Customer | None:
    try:
        async with db.transaction(write=False) as conn:
            row = await conn.fetchrow(
                "SELECT updated_at,name FROM accounting.customers "
                "WHERE organization_id=$1 AND partition=$2 AND customer_id=$3",
                db.tenant,
                key.partition,
                key.customer_id,
            )
    except asyncpg.PostgresError, asyncpg.InterfaceError:
        raise OSError("Report source unavailable") from None
    return (
        batch.Customer(
            partition=key.partition, customer_id=key.customer_id, **dict(row)
        )
        if row
        else None
    )


async def page(
    db: postgres.Accounting, partition: batch.Partition, window: batch.Window
) -> batch.Page:
    if not 1 <= window.limit <= 50:
        raise ValueError("Invalid report size")
    try:
        async with db.transaction(write=False) as conn:
            records = await conn.fetch(
                SELECT_PAGE,
                db.tenant,
                partition.partition,
                *window.after,
                window.snapshot,
                window.limit + 1,
            )
    except asyncpg.PostgresError, asyncpg.InterfaceError:
        raise OSError("Report source unavailable") from None

    rows = []
    for key, stamp, name, _ in records[: window.limit]:
        position = POSITION.validate_python((stamp, key), strict=True)
        try:
            customer = batch.Customer(
                partition=partition.partition,
                customer_id=key,
                updated_at=stamp,
                name=name,
            )
        except ValidationError:
            customer = None
        rows.append(batch.Row(position, customer))
    ceiling = records[0]["ceiling"] if records else window.snapshot or 0
    result = batch.Page(rows, ceiling, len(records) > window.limit)
    # A newer version can move the last pending row beyond this scan's ceiling.
    result.validate(window, mutable=True)
    return result
