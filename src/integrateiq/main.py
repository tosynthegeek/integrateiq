import uvicorn
from fastapi import FastAPI

from integrateiq.core.config import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()
    app = FastAPI(title="IntegrateIQ", debug=config.app_debug)

    @app.get("/health/live", tags=["health"])
    async def liveness() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/health/ready", tags=["health"])
    async def readiness() -> dict[str, str]:
        return {"status": "ready"}

    return app


def main() -> None:
    uvicorn.run(create_app(), host="127.0.0.1", port=8000)
