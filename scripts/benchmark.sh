#!/bin/sh
# Usage: sh scripts/benchmark.sh [events [workers [concurrency [retry_percent]]]]
set -eu
cd "$(dirname "$0")/.."
if [ "$#" -gt 4 ]; then
    echo 'Usage: sh scripts/benchmark.sh [events [workers [concurrency [retry_percent]]]]' >&2
    exit 2
fi
export BENCH_EVENTS="${1:-20}" BENCH_WORKERS="${2:-1}" BENCH_CONCURRENCY="${3:-4}" BENCH_RETRY="${4:-20}"
docker compose up -d --wait --wait-timeout 120 postgres payment-rest erp-soap external-postgres logistics-sftp
uv run --locked pytest -q -W error --tb=short --show-capture=no tests/integration/order_benchmark.py
cat ".local/benchmark-$BENCH_EVENTS-$BENCH_WORKERS-$BENCH_CONCURRENCY-$BENCH_RETRY.json"
