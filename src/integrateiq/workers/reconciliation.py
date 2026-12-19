"""Check one page at a time independently of integration delivery."""

import argparse
import asyncio

import asyncpg
import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.database import create_engine
from integrateiq.modules.reconciliation.queue import process

log = structlog.get_logger()


async def run(settings: Settings, *, once: bool) -> None:
    telemetry.configure(settings, "reconciliation")
    engine = create_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        while True:
            try:
                processed = await process(sessions, settings)
            except (
                SQLAlchemyError,
                asyncpg.PostgresError,
                asyncpg.InterfaceError,
                OSError,
            ):
                log.error("reconciliation.poll_failed")
                if once:
                    raise SystemExit(1) from None
                processed = False
            if once:
                return
            if not processed:
                await asyncio.sleep(2)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process one page")
    asyncio.run(run(Settings(), once=parser.parse_args().once))
