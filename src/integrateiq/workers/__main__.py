"""Run the worker independently of the API."""

import argparse
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from uuid import uuid4

import asyncpg
import structlog
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.broker import Broker, BrokerUnavailable, LeaseLost
from integrateiq.infrastructure.database import create_engine
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.infrastructure.service_bus import open_service_bus
from integrateiq.modules.executions.runner import execute
from integrateiq.modules.executions.service import OwnershipLost, recover
from integrateiq.workers.consumer import consume_next
from integrateiq.workers.publisher import publish_next

log = structlog.get_logger()


@asynccontextmanager
async def open_broker(
    settings: Settings, sessions: async_sessionmaker[AsyncSession]
) -> AsyncIterator[Broker]:
    if settings.broker_backend == "local":
        if settings.app_env not in {"development", "test"}:
            raise SystemExit("The local queue requires development or test")
        yield LocalBroker(sessions)
    else:
        async with open_service_bus(settings) as broker:
            yield broker


async def run(settings: Settings, *, once: bool) -> None:
    telemetry.configure(settings, "worker")
    engine = create_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with open_broker(settings, sessions) as broker:
            await poll(sessions, broker, settings, once=once)
    finally:
        await engine.dispose()


async def measure_queue(sessions: async_sessionmaker[AsyncSession]) -> None:
    if not telemetry.metrics:
        return
    try:
        async with asyncio.timeout(1), sessions() as db:
            row = (
                await db.execute(
                    text("""
                SELECT count(*), coalesce(extract(epoch FROM now()-min(o.due_at)),0)
                FROM executions e JOIN outbox o
                  ON (e.organization_id,e.id,e.generation) =
                     (o.organization_id,o.execution_id,o.generation)
                WHERE e.status IN ('pending','retry_wait') AND o.due_at <= now()
            """)
                )
            ).one()
        meter = telemetry.metrics.get_meter("integrateiq")
        meter.create_gauge("queue.depth").set(row[0])
        meter.create_gauge("queue.lag", unit="s").set(float(row[1]))
    except Exception:
        # Collection must never roll back or prevent a delivery.
        log.warning("worker.queue_measurement_failed")


async def poll(
    sessions: async_sessionmaker[AsyncSession],
    broker: Broker,
    settings: Settings,
    *,
    once: bool,
) -> None:
    loop = asyncio.get_running_loop()
    next_sweep = next_measurement = 0.0
    owner = uuid4()
    handler = partial(execute, sessions, settings)
    while True:
        try:
            if loop.time() >= next_measurement:
                await measure_queue(sessions)
                next_measurement = loop.time() + 60
            if loop.time() >= next_sweep:
                async with sessions.begin() as session:
                    recovered = await recover(session)
                if recovered:
                    telemetry.count("leases.recovered", recovered)
                    log.info("executions.recovered", count=recovered)
                next_sweep = loop.time() + 5
            published = await publish_next(sessions, broker)
            consumed = await consume_next(sessions, broker, owner, handler)
        except (
            BrokerUnavailable,
            OwnershipLost,
            LeaseLost,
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
        if published or consumed or once:
            log.info("worker.poll", published=published, consumed=consumed)
        if once:
            return
        if not published and not consumed:
            await asyncio.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once",
        action="store_true",
        help="Sweep once, publish one due message and consume at most one delivery",
    )
    args = parser.parse_args()
    asyncio.run(run(Settings(), once=args.once))
