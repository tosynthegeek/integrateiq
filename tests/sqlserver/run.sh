#!/bin/sh
# Run against an isolated platform database and synthetic partner records.
set -eu
sh scripts/start-reporting.sh
docker compose up -d --wait postgres external-postgres
docker compose exec -T external-postgres psql -U accounting_owner -d accounting \
    -v ON_ERROR_STOP=1 < simulators/imports.sql
docker compose build api
database="report_test_$(openssl rand -hex 12)"
docker compose exec -T postgres createdb -U integrateiq "$database"
trap 'docker compose exec -T postgres dropdb -U integrateiq "$database"' EXIT
docker compose run --rm --no-deps -T -v ./examples:/examples:ro \
    -e "DATABASE_URL=postgresql+asyncpg://integrateiq:localdev@postgres:5432/$database" \
    api sh -c 'alembic upgrade head && python -' < tests/sqlserver/contracts.py
