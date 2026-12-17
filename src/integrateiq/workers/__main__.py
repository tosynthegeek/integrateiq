"""Run the local worker independently of the API."""

import argparse
import asyncio

import asyncpg
import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure.database import create_engine
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.modules.executions.service import recover
from integrateiq.workers.publisher import publish_next

log = structlog.get_logger()


async def run(settings: Settings, *, once: bool) -> None:
    if settings.app_env not in {"development", "test"}:
        raise SystemExit("The local worker requires development or test")
    engine = create_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    broker = LocalBroker(sessions)
    loop = asyncio.get_running_loop()
    next_sweep = 0.0
    try:
        while True:
            try:
                if loop.time() >= next_sweep:
                    async with sessions.begin() as session:
                        recovered = await recover(session)
                    if recovered:
                        log.info("executions.recovered", count=recovered)
                    next_sweep = loop.time() + 5
                published = await publish_next(sessions, broker)
            except (
                OSError,
                SQLAlchemyError,
                asyncpg.PostgresError,
                asyncpg.InterfaceError,
                ValueError,
            ):
                log.error("worker.poll_failed")
                if once:
                    raise SystemExit(1) from None
                await asyncio.sleep(1)
                continue
            if published or once:
                log.info("outbox.poll", published=published)
            if once:
                return
            if not published:
                await asyncio.sleep(1)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once",
        action="store_true",
        help="Sweep once and publish at most one due message",
    )
    args = parser.parse_args()
    asyncio.run(run(Settings(), once=args.once))
