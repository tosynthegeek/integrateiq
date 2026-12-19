"""One bounded scheduler tick, exclusively for the configured managed identity."""

from fastapi import APIRouter, HTTPException, Request

from integrateiq.core.config import Settings
from integrateiq.modules.identity.entra import KeysUnavailable, Verifier
from integrateiq.workers.scheduler import tick

router = APIRouter()


@router.post("/internal/v1/tick", include_in_schema=False)
async def dispatch(request: Request) -> dict[str, int]:
    settings: Settings = request.app.state.settings
    config = settings.azure
    verifier: Verifier | None = getattr(request.app.state, "entra", None)
    if (
        not config
        or not config.timer_client_id
        or not config.timer_principal_id
        or not verifier
    ):
        raise HTTPException(404, "Timer disabled")
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not headers[0].startswith("Bearer "):
        raise HTTPException(401, "Authentication required")
    try:
        allowed = await verifier.timer(
            headers[0][7:], config.timer_client_id, config.timer_principal_id
        )
    except KeysUnavailable:
        raise HTTPException(503, "Identity provider unavailable") from None
    if not allowed:
        raise HTTPException(403, "Timer access denied")
    workflows, checks = await tick(request.app.state.sessions, settings)
    return {"workflows": workflows, "reconciliation": checks}
