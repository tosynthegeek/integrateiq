"""Exercise the cleanup command on temporary partner data only."""

import runpy
import sqlite3
from contextlib import closing
from pathlib import Path

from integrateiq.modules.identity.seed import demo_id


def test_reset_is_scoped_and_preview_does_not_remove_data(tmp_path: Path) -> None:
    reset = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "scripts/reset-demo.py")
    )
    north = str(demo_id("north"))
    foreign = str(demo_id("another"))
    order = "PO-d3a0" + "1" * 28
    load = "BENCH-" + "2" * 32
    other = "PO-" + "1" * 32
    with closing(sqlite3.connect(tmp_path / "orders.db")) as db:
        db.execute("CREATE TABLE requests(tenant TEXT, order_id TEXT)")
        db.executemany(
            "INSERT INTO requests VALUES(?, ?)",
            [(north, order), (north, load), (north, other), (foreign, load)],
        )
        db.commit()
        directory = tmp_path / "shipments"
        directory.mkdir()
        for name in [order, load, other]:
            (directory / f"shipment-{name}.csv").touch()
        (tmp_path / ("held-d3a0" + "1" * 28)).touch()
        for apply in [False, True]:
            assert reset["clean_erp"](tmp_path, apply) == 2
            assert reset["clean_files"](tmp_path, apply) == 3
        assert reset["clean_erp"](tmp_path, False) == 0
        assert reset["clean_files"](tmp_path, False) == 0
        assert set(db.execute("SELECT * FROM requests")) == {
            (north, other),
            (foreign, load),
        }
        assert (directory / f"shipment-{other}.csv").exists()
