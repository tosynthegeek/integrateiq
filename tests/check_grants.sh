#!/bin/sh
# Local Compose database only. Keep principals and permissions transaction-local.
set -eu
{
  echo 'BEGIN;'
  for role in api worker reconciliation diagnostics indexer; do
    printf 'CREATE ROLE "checkiq-%s";\n' "$role"
  done
  sed -e '/^BEGIN;$/d' -e '/^COMMIT;$/d' infra/grants.sql
  cat <<'SQL'
DO $$
BEGIN
  IF has_table_privilege('checkiq-diagnostics', 'executions', 'UPDATE')
     OR has_table_privilege('checkiq-indexer', 'trigger_events', 'SELECT')
     OR has_table_privilege('checkiq-worker', 'memberships', 'UPDATE')
     OR has_table_privilege('checkiq-api', 'audit_events', 'DELETE')
     OR NOT has_table_privilege('checkiq-api', 'proposals', 'INSERT')
     OR NOT has_table_privilege('checkiq-worker', 'executions', 'UPDATE')
     OR NOT has_table_privilege('checkiq-reconciliation', 'reconciliation_findings', 'INSERT')
  THEN RAISE EXCEPTION 'Unexpected runtime permissions';
  END IF;
END $$;
ROLLBACK;
SQL
} | docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -v prefix=checkiq -v ai=true -U integrateiq -d integrateiq
