#!/bin/sh
# Run from the project root with the local PostgreSQL service running.
set -eu
if [ "${ACCEPT_EULA:-N}" != Y ]; then
    echo "Review the Service Bus emulator and SQL Server Linux licenses in docs/reliability.md." >&2
    exit 1
fi

MSSQL_SA_PASSWORD="Sb!7$(openssl rand -hex 20)"
export MSSQL_SA_PASSWORD
emulator_compose() {
    docker compose -p "integrateiq-servicebus-tests-$$" -f tests/servicebus/compose.yaml "$@"
}

trap 'emulator_compose down' EXIT
emulator_compose up -d
curl --fail --silent --show-error --retry 30 --retry-all-errors --retry-delay 3 \
    --max-time 4 http://127.0.0.1:5300/health
TEST_SERVICE_BUS_EMULATOR=1 uv run --locked pytest -W error tests/integration/test_broker_contract.py
