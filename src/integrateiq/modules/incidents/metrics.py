"""Operational snapshot. The execution cohort is based on acceptance time."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class Latency(BaseModel):
    samples: int
    p50_ms: float | None
    p95_ms: float | None


class Summary(BaseModel):
    since: datetime
    as_of: datetime
    accepted: int
    started: int
    succeeded: int
    failed: int
    outcome_unknown: int
    cancelled: int
    retries: int
    success_rate: float | None
    execution_latency: Latency
    connector_latency: dict[str, Latency]
    queue_depth: int
    queue_lag_seconds: float
    expired_leases: int
    interrupted_attempts: int
    discrepancies: int
    reconciliation_lag_seconds: float
    unresolved_incidents: int
    alerts: int


# One snapshot for the whole dashboard. Live backlog includes overdue work
# from before the reporting window. Only timed attempts contribute latency.
_REPORT = text("""
WITH bounds AS (
    SELECT statement_timestamp() AS as_of,
        statement_timestamp() - make_interval(hours => :hours) AS since
), runs AS (
    SELECT count(*) AS accepted,
        count(*) FILTER (WHERE fencing_token > 0) AS started,
        count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
        count(*) FILTER (WHERE status = 'failed') AS failed,
        count(*) FILTER (WHERE status = 'outcome_unknown') AS outcome_unknown,
        count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
        coalesce(sum(retry_count), 0) AS retries,
        count(finished_at) AS samples,
        percentile_cont(0.50) WITHIN GROUP
            (ORDER BY extract(epoch FROM finished_at-created_at)*1000) AS p50_ms,
        percentile_cont(0.95) WITHIN GROUP
            (ORDER BY extract(epoch FROM finished_at-created_at)*1000) AS p95_ms
    FROM executions, bounds
    WHERE organization_id = :tenant AND created_at BETWEEN since AND as_of
), attempts AS (
    SELECT connector,
        count(*) FILTER (WHERE status = 'interrupted') AS lost,
        count(*) FILTER (WHERE status IN ('succeeded','failed','outcome_unknown'))
            AS samples,
        percentile_cont(0.50) WITHIN GROUP
            (ORDER BY extract(epoch FROM finished_at-started_at)*1000)
            FILTER (WHERE status <> 'interrupted') AS p50_ms,
        percentile_cont(0.95) WITHIN GROUP
            (ORDER BY extract(epoch FROM finished_at-started_at)*1000)
            FILTER (WHERE status <> 'interrupted') AS p95_ms
    FROM step_attempts, bounds
    WHERE organization_id = :tenant AND started_at BETWEEN since AND as_of
        AND kind <> 'reuse'
    GROUP BY connector
), ready AS (
    SELECT count(*) AS queue_depth,
        coalesce(extract(epoch FROM max(as_of-o.due_at)), 0) AS queue_lag_seconds
    FROM executions e JOIN outbox o ON e.organization_id = o.organization_id
        AND e.id = o.execution_id AND e.generation = o.generation
    CROSS JOIN bounds
    WHERE e.organization_id = :tenant AND e.status IN ('pending','retry_wait')
        AND o.due_at <= as_of
)
SELECT bounds.*, runs.*, ready.*,
    (SELECT coalesce(sum(lost),0) FROM attempts) AS interrupted_attempts,
    (SELECT json_object_agg(connector, json_build_object('samples', samples,
        'p50_ms', p50_ms, 'p95_ms', p95_ms)) FROM attempts
        WHERE connector IS NOT NULL AND samples > 0) AS connector_latency,
    (SELECT count(*) FROM executions WHERE organization_id = :tenant
        AND lease_expires_at <= as_of) AS expired_leases,
    (SELECT coalesce(sum(discrepancies),0) FROM reconciliation_runs
        WHERE organization_id = :tenant AND created_at BETWEEN since AND as_of)
        AS discrepancies,
    (SELECT coalesce(extract(epoch FROM as_of-min(created_at)),0)
        FROM reconciliation_runs WHERE organization_id = :tenant
        AND finished_at IS NULL) AS reconciliation_lag_seconds,
    (SELECT count(*) FROM incidents WHERE organization_id = :tenant
        AND status <> 'resolved') AS unresolved_incidents,
    (SELECT count(*) FROM incident_alerts WHERE organization_id = :tenant
        AND created_at BETWEEN since AND as_of) AS alerts
FROM bounds, runs, ready
""")


async def summary(session: AsyncSession, tenant: UUID, hours: int) -> Summary:
    row = (
        (await session.execute(_REPORT, {"tenant": tenant, "hours": hours}))
        .mappings()
        .one()
    )
    completed = row["succeeded"] + row["failed"] + row["outcome_unknown"]
    return Summary.model_validate(
        {
            **row,
            "success_rate": row["succeeded"] / completed if completed else None,
            "execution_latency": Latency.model_validate(dict(row)),
            "connector_latency": row["connector_latency"] or {},
        }
    )
