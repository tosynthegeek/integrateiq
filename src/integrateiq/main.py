from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.core.http import install_http_handlers
from integrateiq.infrastructure import telemetry
from integrateiq.infrastructure.database import create_engine, is_ready
from integrateiq.modules.assistant.conversations import router as conversations_router
from integrateiq.modules.assistant.documents import router as documents_router
from integrateiq.modules.assistant.router import router as diagnosis_router
from integrateiq.modules.audit.router import router as audit_router
from integrateiq.modules.connections.router import router as connections_router
from integrateiq.modules.executions.dead_letters import router as dead_letters_router
from integrateiq.modules.executions.router import router as executions_router
from integrateiq.modules.identity.entra import Verifier
from integrateiq.modules.identity.members import router as members_router
from integrateiq.modules.identity.router import router as identity_router
from integrateiq.modules.incidents.approval import router as proposals_router
from integrateiq.modules.incidents.router import router as incidents_router
from integrateiq.modules.reconciliation.router import router as reconciliation_router
from integrateiq.modules.triggers.gateway import router as gateway_router
from integrateiq.modules.triggers.router import router as triggers_router
from integrateiq.modules.triggers.timer import router as timer_router
from integrateiq.modules.workflows.router import router as workflows_router


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        telemetry.configure(config, "api")
        engine = create_engine(config)
        app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="IntegrateIQ", debug=config.app_debug, lifespan=lifespan)
    app.state.settings = config
    app.state.active_probes = set()
    if config.auth_backend == "entra" and config.entra:
        app.state.entra = Verifier(config.entra)
    app.include_router(conversations_router)
    app.include_router(documents_router)
    app.include_router(diagnosis_router)
    app.include_router(audit_router)
    install_http_handlers(app)
    app.include_router(identity_router)
    app.include_router(members_router)
    app.include_router(dead_letters_router)
    app.include_router(connections_router)
    app.include_router(workflows_router)
    app.include_router(triggers_router)
    app.include_router(timer_router)
    app.include_router(gateway_router)
    app.include_router(executions_router)
    app.include_router(reconciliation_router)
    app.include_router(incidents_router)
    app.include_router(proposals_router)

    @app.get("/health/live", tags=["health"])
    async def liveness() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/health/ready", tags=["health"])
    async def readiness() -> dict[str, str]:
        if not await is_ready(app.state.sessions):
            raise HTTPException(status_code=503, detail="Database unavailable")
        return {"status": "ready"}

    if Path("/app/dashboard").is_dir():
        app.mount("/", StaticFiles(directory="/app/dashboard", html=True))
    return app


def main() -> None:
    uvicorn.run(create_app(), host="127.0.0.1", port=8000, access_log=False)
