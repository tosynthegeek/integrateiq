"""Dispatch due workflow and reconciliation schedules on the database clock."""

import argparse
import asyncio

import asyncpg
import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.database import create_engine
from integrateiq.modules.reconciliation import service as reconciliation
from integrateiq.modules.triggers.scheduling import BATCH_SIZE, dispatch_due
from integrateiq.modules.triggers.service import WorkflowUnavailable

log = structlog.get_logger()


async def tick(sessions: async_sessionmaker, settings: Settings) -> tuple[int, int]:
    async with sessions.begin() as session:
        processed = await dispatch_due(session, settings)
    async with sessions.begin() as session:
        checks = await reconciliation.dispatch_due(session, BATCH_SIZE)
    return processed, checks


async def run(settings: Settings, *, once: bool) -> None:
    telemetry.configure(settings, "scheduler")
    engine = create_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        while True:
            try:
                processed, checks = await tick(sessions, settings)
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
            if processed or checks or once:
                log.info("scheduler.tick", processed=processed, reconciliation=checks)
            if once:
                return
            if max(processed, checks) < BATCH_SIZE:
                await asyncio.sleep(5)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process one bounded batch")
    asyncio.run(run(Settings(), once=parser.parse_args().once))
