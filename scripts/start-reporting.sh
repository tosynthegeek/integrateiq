#!/bin/sh
# Keep the local administrator password separate from API and worker settings.
set -eu
if [ "${ACCEPT_EULA:-N}" != Y ]; then
    echo "Review the SQL Server Linux license in docs/connectors.md before starting." >&2
    exit 1
fi
umask 077
mkdir -p .local
if [ ! -s .local/reporting-admin ]; then
    printf 'Local!7%s\n' "$(openssl rand -hex 24)" > .local/reporting-admin
fi
export REPORTING_SA_PASSWORD
REPORTING_SA_PASSWORD=$(cat .local/reporting-admin)
docker compose up -d --wait --wait-timeout 180 reporting
docker compose exec -T reporting sh -c \
    'SQLCMDPASSWORD="$MSSQL_SA_PASSWORD" /opt/mssql-tools18/bin/sqlcmd -U sa -S localhost -C -b' \
    < simulators/reporting.sql
