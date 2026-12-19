#!/bin/sh
# Run from any working directory. Use the Compose simulators and disposable test DBs.
set -eu
cd "$(dirname "$0")/.."
uv sync --locked
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked pyright
(
    cd frontend
    npm ci
    npm run lint
    npm test
    npm run build
    npx playwright install chromium --only-shell
)
docker compose up -d --build --wait --wait-timeout 120 \
    postgres external-postgres payment-rest erp-soap logistics-sftp
export TEST_ORDER_DEMO=1 TEST_IMPORTS=1 TEST_ERP_SIMULATOR=1 TEST_PAYMENT_SIMULATOR=1
export TEST_ACCOUNTING_SIMULATOR=1 TEST_DASHBOARD=1
uv run --locked pytest -q -W error --tb=short --show-capture=no
uv run --locked python -m integrateiq.modules.assistant.evaluate
if [ "${ACCEPT_EULA:-N}" = Y ]; then
    sh tests/sqlserver/run.sh
    sh tests/servicebus/run.sh
else
    echo 'SQL Server reporting and Service Bus emulator suites omitted. Review the licenses in docs/reliability.md.'
fi
