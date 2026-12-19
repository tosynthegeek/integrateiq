"""Run release control flow with shell doubles. Never use an Azure session."""

import subprocess
from pathlib import Path

import pytest

HARNESS = """
set -eu
PREFIX=sampleiq
GITHUB_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
digest=sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
az() {
    echo "$*" >&2
    case "$*" in
        "acr repository show"*) echo "$digest" ;;
        "containerapp job update"*) ;;
        "containerapp job start"*) echo "migration-1" ;;
        "containerapp job execution show"*) echo "$STATUS" ;;
        "containerapp list"*)
            printf '%s\\n' sampleiq-api sampleiq-worker sampleiq-reconciliation ;;
        "containerapp update"*) ;;
        "containerapp show"*latestReadyRevisionName*) echo revision ;;
        "containerapp revision show"*)
            if [[ "$READY" == yes ]]; then
                echo "sampleiqacr.azurecr.io/integrateiq@$digest"
            else
                echo "old"
            fi ;;
        "containerapp show"*ingress*) echo "api.invalid" ;;
        *) exit 99 ;;
    esac
}
curl() { echo "$*" >&2; }
sleep() { true; }
source scripts/release.sh deploy
"""


@pytest.mark.parametrize(
    ("status", "ready", "result"),
    [
        ("Failed", "yes", 5),
        ("Running", "yes", 6),
        ("Succeeded", "no", 8),
        ("Succeeded", "yes", 0),
    ],
)
def test_release_is_gated_by_migration_and_ready_digest(
    status: str, ready: str, result: int
) -> None:
    run = subprocess.run(
        ["bash", "-c", HARNESS],
        cwd=Path(__file__).resolve().parents[2],
        env={"PATH": "/usr/bin:/bin", "STATUS": status, "READY": ready},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert run.returncode == result, run.stderr
    assert run.stderr.count("containerapp job start") == 1
    assert run.stderr.count("containerapp update") == {0: 3, 8: 1, 5: 0, 6: 0}[result]
    assert ("https://api.invalid/health/ready" in run.stderr) == (result == 0)
