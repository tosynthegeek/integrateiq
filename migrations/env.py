import asyncio

from alembic import context
from sqlalchemy import text
from sqlalchemy.engine import Connection

from integrateiq.core.config import Settings
from integrateiq.infrastructure import local_broker  # noqa: F401
from integrateiq.infrastructure.database import Base, create_engine
from integrateiq.modules.assistant import models as assistant_models  # noqa: F401
from integrateiq.modules.audit import models as audit_models  # noqa: F401
from integrateiq.modules.connections import models as connection_models  # noqa: F401
from integrateiq.modules.executions import checkpoints  # noqa: F401
from integrateiq.modules.executions import models as execution_models  # noqa: F401
from integrateiq.modules.identity import models as identity_models  # noqa: F401
from integrateiq.modules.incidents import models as incident_models  # noqa: F401
from integrateiq.modules.incidents import proposals  # noqa: F401
from integrateiq.modules.reconciliation import models as reconciliation_models  # noqa: F401
from integrateiq.modules.triggers import models as trigger_models  # noqa: F401
from integrateiq.modules.workflows import models as workflow_models  # noqa: F401


def migrate(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        compare_server_default=True,
    )
    with context.begin_transaction():
        # Serialize DDL and refuse concurrent releases instead of waiting on drift.
        if not connection.scalar(text("SELECT pg_try_advisory_xact_lock(778924619)")):
            raise RuntimeError("Another schema migration is running")
        context.run_migrations()


async def run_online() -> None:
    engine = create_engine(Settings())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_online())
