import asyncio
import ssl
from functools import partial

import asyncpg
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from integrateiq.core.config import Settings
from integrateiq.infrastructure import managed


class Base(DeclarativeBase):
    pass


def create_engine(settings: Settings) -> AsyncEngine:
    if settings.azure:
        return create_async_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            hide_parameters=True,
            pool_size=4,
            max_overflow=2,
            pool_recycle=1800,
            connect_args={
                "ssl": ssl.create_default_context(),
                "password": partial(managed.database_password, settings.azure),
                "timeout": 15,
            },
        )
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        hide_parameters=True,
    )


async def is_ready(sessions: async_sessionmaker[AsyncSession]) -> bool:
    try:
        async with asyncio.timeout(2), sessions() as session:
            # Resolve the required tables without reading any tenant data.
            await session.execute(
                text(
                    "SELECT revision FROM memberships WHERE active UNION ALL "
                    "SELECT 1 FROM audit_events UNION ALL "
                    "SELECT 1 FROM connection_versions UNION ALL "
                    "SELECT 1 FROM workflows UNION ALL "
                    "SELECT 1 FROM workflow_versions UNION ALL "
                    "SELECT 1 FROM schedules UNION ALL "
                    "SELECT 1 FROM checkpoints UNION ALL "
                    "SELECT 1 FROM quarantine UNION ALL "
                    "SELECT 1 FROM reconciliation_rules UNION ALL "
                    "SELECT 1 FROM reconciliation_runs UNION ALL "
                    "SELECT 1 FROM reconciliation_findings UNION ALL "
                    "SELECT 1 FROM documents UNION ALL "
                    "SELECT 1 FROM document_chunks UNION ALL "
                    "SELECT 1 FROM diagnoses UNION ALL "
                    "SELECT 1 FROM assistant_conversations UNION ALL "
                    "SELECT 1 FROM proposals UNION ALL "
                    "SELECT 1 FROM incidents UNION ALL "
                    "SELECT 1 FROM incident_occurrences UNION ALL "
                    "SELECT 1 FROM incident_policies UNION ALL "
                    "SELECT 1 FROM incident_alerts UNION ALL "
                    "SELECT 1 FROM trigger_events UNION ALL "
                    "SELECT fencing_token FROM executions WHERE "
                    "verification_key IS NULL AND replay_of IS NULL "
                    "AND finished_at IS NULL AND NOT cancel_requested UNION ALL "
                    "SELECT 1 FROM business_effects UNION ALL "
                    "SELECT 1 FROM step_executions UNION ALL "
                    "SELECT 1 FROM step_attempts WHERE connector IS NULL UNION ALL "
                    "SELECT 1 FROM outbox WHERE dead_lettered_at IS NULL "
                    "AND traceparent IS NULL UNION ALL "
                    "SELECT 1 FROM local_jobs WHERE traceparent IS NULL LIMIT 0"
                )
            )
    except OSError, SQLAlchemyError, asyncpg.PostgresError, asyncpg.InterfaceError:
        return False
    return True
