"""Run under the timer's own Python environment. Never contact Azure."""

import importlib
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "timer"))
timer = importlib.import_module("function_app")


def main() -> None:
    target = "https://demo.invalid/internal/v1/tick"
    scope = "api://test/.default"
    with (
        patch.dict(
            os.environ,
            DISPATCH_URL=target,
            DISPATCH_SCOPE=scope,
            TIMER_CLIENT_ID="timer",
        ),
        patch.object(timer, "ManagedIdentityCredential") as identity,
        patch.object(timer.httpx, "post") as post,
    ):
        credential = identity.return_value.__enter__.return_value
        credential.get_token.return_value.token = "synthetic"
        functions = timer.app.get_functions()
        assert len(functions) == 1
        functions[0].get_user_function()(MagicMock())
        credential.get_token.assert_called_once_with(scope)
        post.assert_called_once_with(
            target,
            headers={"Authorization": "Bearer synthetic"},
            timeout=30,
            follow_redirects=False,
            trust_env=False,
        )
        post.return_value.raise_for_status.assert_called_once()
        print("Timer binding and authenticated dispatch verified")


if __name__ == "__main__":
    main()
