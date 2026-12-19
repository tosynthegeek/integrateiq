-- Execute as the migration owner in integrateiq after upgrading the schema.
-- psql -v prefix=sampleiq -v ai=false -f infra/grants.sql
\set ON_ERROR_STOP on
\set api :prefix '-api'
\set worker :prefix '-worker'
\set reconciliation :prefix '-reconciliation'
\set diagnostics :prefix '-diagnostics'
\set indexer :prefix '-indexer'

BEGIN;
GRANT USAGE ON SCHEMA public TO :"api", :"worker", :"reconciliation";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"api";
GRANT INSERT, UPDATE ON memberships, connections, connection_versions, workflows,
    workflow_versions, schedules, proposals, incident_policies, incidents,
    executions, outbox, trigger_events, step_executions, step_attempts,
    business_effects, checkpoints, reconciliation_rules, reconciliation_runs,
    documents, document_chunks, diagnoses, assistant_conversations TO :"api";
GRANT UPDATE ON organizations TO :"api";
GRANT INSERT ON audit_events, incident_occurrences, incident_alerts TO :"api";
GRANT DELETE ON schedules, document_chunks TO :"api";

GRANT SELECT ON organizations, connections, connection_versions, workflows,
    workflow_versions, trigger_events, proposals, reconciliation_runs, reconciliation_rules,
    reconciliation_findings, incident_policies, incident_alerts, incident_occurrences,
    incidents, executions, outbox, step_executions, step_attempts, checkpoints,
    quarantine, business_effects TO :"worker";
GRANT INSERT, UPDATE ON executions, outbox, step_executions, step_attempts,
    business_effects, checkpoints, quarantine, incidents TO :"worker";
GRANT INSERT ON incident_occurrences, incident_alerts TO :"worker";
GRANT UPDATE (revision) ON connections TO :"worker";
GRANT UPDATE (name) ON workflows TO :"worker";

GRANT SELECT ON organizations, connections, connection_versions, workflows,
    workflow_versions, reconciliation_rules, reconciliation_runs, reconciliation_findings,
    incidents, incident_occurrences, incident_policies, incident_alerts, checkpoints,
    business_effects, executions, step_attempts, trigger_events TO :"reconciliation";
GRANT UPDATE (revision) ON connections TO :"reconciliation";
GRANT UPDATE ON reconciliation_runs TO :"reconciliation";
GRANT INSERT, UPDATE ON incidents TO :"reconciliation";
GRANT INSERT ON reconciliation_findings, incident_occurrences, incident_alerts TO :"reconciliation";

\if :ai
GRANT USAGE ON SCHEMA public TO :"diagnostics", :"indexer";
GRANT SELECT ON organizations, memberships, incidents, incident_occurrences,
    workflow_versions, executions, step_attempts, diagnoses, documents, document_chunks,
    assistant_conversations TO :"diagnostics";
GRANT UPDATE ON diagnoses TO :"diagnostics";
GRANT DELETE, UPDATE ON assistant_conversations TO :"diagnostics";
GRANT SELECT ON documents, document_chunks TO :"indexer";
GRANT UPDATE (indexed) ON documents TO :"indexer";
\endif
COMMIT;
