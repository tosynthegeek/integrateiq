"""Preview or remove only the reserved synthetic order IDs in local Compose."""

import argparse
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from integrateiq.modules.identity.seed import demo_id

NORTH, SOUTH = str(demo_id("north")), str(demo_id("south"))
# The d3a0 prefix distinguishes the signed demo from normal integration tests.
PATTERN = r"^(BENCH-[0-9a-f]{32}|(PO|HOLD|SCHEMA)-d3a0[0-9a-f]{28})$"


def clean_erp(root: Path, apply: bool) -> int:
    with closing(sqlite3.connect(f"file:{root}/orders.db?mode=rw", uri=True)) as db, db:
        keys = [
            (tenant, order)
            for tenant, order in db.execute(
                "SELECT tenant, order_id FROM requests WHERE tenant IN (?, ?)",
                (NORTH, SOUTH),
            )
            if re.fullmatch(PATTERN, order)
        ]
        if apply:
            db.executemany("DELETE FROM requests WHERE tenant=? AND order_id=?", keys)
        return len(keys)


def clean_files(root: Path, apply: bool) -> int:
    files = []
    for directory in ("shipments", "shipments-south"):
        folder = root / directory
        if folder.is_symlink():
            raise ValueError("Unexpected simulator directory")
        files.extend(
            path
            for path in folder.glob("shipment-*.csv")
            if re.fullmatch(PATTERN, path.stem.removeprefix("shipment-"))
        )
    files.extend(
        path
        for path in root.glob("held-*")
        if re.fullmatch(r"held-d3a0[0-9a-f]{28}", path.name)
    )
    if apply:
        for path in files:
            path.unlink(missing_ok=True)
    return len(files)


def ledger_statement(apply: bool) -> str:
    operation = "DELETE" if apply else "SELECT count(*) AS ledger_rows"
    return (
        f"{operation} FROM accounting.order_ledger WHERE organization_id IN "
        f"('{NORTH}','{SOUTH}') AND order_id ~ '{PATTERN}'"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--inside", choices=("erp-soap", "logistics-sftp"), help=argparse.SUPPRESS
    )
    args = parser.parse_args()
    if args.inside:
        clean = clean_erp if args.inside == "erp-soap" else clean_files
        print(args.inside, clean(Path("/app/.local/storage"), args.apply))
        return
    print(
        "Removing synthetic partner records"
        if args.apply
        else "Preview only. Run again with --apply to remove these records.",
        flush=True,
    )
    command = ["docker", "compose", "exec", "-T"]
    for service in ("erp-soap", "logistics-sftp"):
        subprocess.run(
            [
                *command,
                service,
                "python",
                "-",
                "--inside",
                service,
                *(["--apply"] if args.apply else []),
            ],
            input=Path(__file__).read_bytes(),
            check=True,
            timeout=60,
        )
    subprocess.run(
        [
            *command,
            "external-postgres",
            "psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "accounting_owner",
            "-d",
            "accounting",
            "-c",
            ledger_statement(args.apply),
        ],
        check=True,
        timeout=60,
    )


if __name__ == "__main__":
    main()
