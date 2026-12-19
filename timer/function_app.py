"""Azure Functions entrypoint. All scheduling decisions live in PostgreSQL."""

import os

import azure.functions as func
import httpx
from azure.identity import ManagedIdentityCredential

app = func.FunctionApp()


@app.timer_trigger(schedule="0 * * * * *", arg_name="timer", use_monitor=True)
def dispatch(timer: func.TimerRequest) -> None:
    url = os.environ["DISPATCH_URL"]
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    with ManagedIdentityCredential(client_id=os.environ["TIMER_CLIENT_ID"]) as identity:
        token = identity.get_token(os.environ["DISPATCH_SCOPE"])
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token.token}"},
            timeout=30,
            follow_redirects=False,
            trust_env=False,
        )
        response.raise_for_status()
