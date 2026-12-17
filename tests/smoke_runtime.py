"""Run inside the built image with the API running and migrations applied."""

import ctypes
import json
import os
from configparser import ConfigParser
from importlib.util import find_spec
from urllib.request import urlopen

import aioodbc
import asyncpg
import pyodbc


def main() -> None:
    assert os.getuid() != 0, "The API must run as a non-root user"
    assert find_spec("pytest") is None, "Development dependencies in runtime image"

    driver = "ODBC Driver 18 for SQL Server"
    assert driver in pyodbc.drivers(), "SQL Server driver not registered"
    registry = ConfigParser()
    registry.read("/etc/odbcinst.ini")
    library = registry[driver]["Driver"]
    ctypes.CDLL(library)
    print(f"Loaded {library} with aioodbc {aioodbc.__version__} available")

    for path, status in [("live", "alive"), ("ready", "ready")]:
        with urlopen(f"http://127.0.0.1:8000/health/{path}", timeout=5) as response:
            assert response.status == 200
            assert json.load(response) == {"status": status}
    print(f"API and PostgreSQL ready with asyncpg {asyncpg.__version__}")


if __name__ == "__main__":
    main()
