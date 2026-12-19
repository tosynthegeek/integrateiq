#!/bin/sh
# Use the same isolated database, seeded identities and assertions as CI.
set -eu
cd "$(dirname "$0")/.."
case "${1:-happy}" in
    happy|sftp-denied|erp-schema) scenario=${1:-happy} ;;
    *) echo "Usage: sh scripts/order-demo.sh [happy|sftp-denied|erp-schema]" >&2; exit 2 ;;
esac
docker compose up -d --build --wait --wait-timeout 90 \
    postgres payment-rest erp-soap external-postgres logistics-sftp
TEST_ORDER_DEMO=1 uv run --locked pytest -q -s --tb=short \
    "tests/integration/test_order_demo.py::test_signed_order[$scenario]"
