"""Dispatch due UTC schedules to the existing execution outbox."""

import argparse
import asyncio

import asyncpg
import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure.database import create_engine
from integrateiq.modules.triggers.scheduling import BATCH_SIZE, dispatch_due
from integrateiq.modules.triggers.service import WorkflowUnavailable

log = structlog.get_logger()


async def run(settings: Settings, *, once: bool) -> None:
    engine = create_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        while True:
            try:
                async with sessions.begin() as session:
                    processed = await dispatch_due(session, settings)
            except (
                WorkflowUnavailable,
                SQLAlchemyError,
                asyncpg.PostgresError,
                asyncpg.InterfaceError,
                OSError,
            ):
                log.error("scheduler.tick_failed")
                if once:
                    raise SystemExit(1) from None
                await asyncio.sleep(5)
                continue
            if processed or once:
                log.info("scheduler.tick", processed=processed)
            if once:
                return
            if processed < BATCH_SIZE:
                await asyncio.sleep(5)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process one bounded batch")
    asyncio.run(run(Settings(), once=parser.parse_args().once))
