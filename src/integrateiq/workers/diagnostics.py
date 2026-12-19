"""Dedicated optional worker. No integration queue or partner credentials needed."""

import argparse
import asyncio
from time import monotonic

import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.database import create_engine
from integrateiq.modules.assistant.conversations import purge
from integrateiq.modules.assistant.queue import process

log = structlog.get_logger()


async def run(settings: Settings, *, once: bool, index: bool = False) -> None:
    cleanup_at = 0.0
    telemetry.configure(settings, "diagnostics")
    engine = create_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        while True:
            try:
                if not index and monotonic() >= cleanup_at:
                    async with sessions.begin() as db:
                        more = await purge(db)
                    cleanup_at = monotonic() + (0 if more else 60)
                if settings.ai_backend == "disabled":
                    return
                if index:
                    from integrateiq.modules.assistant.azure import synchronize

                    async with asyncio.timeout(30):
                        processed = await synchronize(settings, sessions)
                else:
                    processed = await process(sessions, settings)
            except Exception:
                log.error("diagnostics.poll_failed", index=index)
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
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--index", action="store_true", help="Sync document versions to Azure AI Search"
    )
    args = parser.parse_args()
    asyncio.run(run(Settings(), once=args.once, index=args.index))
