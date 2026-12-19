"""Run the reset query in an isolated test database, away from partner data."""

import runpy
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest

from integrateiq.core.config import Settings
from integrateiq.modules.identity.seed import demo_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_reset_ledger_scope(empty_database: Settings) -> None:
    script = Path(__file__).resolve().parents[2] / "scripts/reset-demo.py"
    statement = runpy.run_path(str(script))["ledger_statement"]
    url = empty_database.database_url.get_secret_value()
    db = await asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        await db.execute(
            "CREATE SCHEMA accounting;"
            "CREATE TABLE accounting.order_ledger(organization_id uuid, order_id text)"
        )
        north, south = demo_id("north"), demo_id("south")
        benchmark = "BENCH-" + uuid4().hex
        ordinary = [
            (uuid4(), benchmark),
            (north, "PO-" + "a" * 32),
            (south, benchmark + "x"),
        ]
        await db.executemany(
            "INSERT INTO accounting.order_ledger VALUES ($1, $2)",
            [*ordinary, (south, benchmark), (north, "HOLD-d3a0" + "e" * 28)],
        )
        assert await db.fetchval(statement(False)) == 2
        assert await db.execute(statement(True)) == "DELETE 2"
        assert await db.fetchval(statement(False)) == 0
        rows = await db.fetch("SELECT * FROM accounting.order_ledger")
        assert {tuple(row) for row in rows} == set(ordinary)
    finally:
        await db.close()
