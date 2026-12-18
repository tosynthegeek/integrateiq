import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, CircleAlert, RefreshCw } from "lucide-react";
import { useState } from "react";
import { type Api, ApiError, type IncidentAction, type Membership, type Occurrence } from "./api";
import { Diagnostics } from "./Diagnostics";
import { label, timestamp } from "./format";
import { RecoveryPanel } from "./RecoveryPanel";
import { Status, TimelinePanel } from "./Timeline";

type Props = { api: Api; membership: Membership };

function Evidence({ api, org, row }: { api: Api; org: string; row: Occurrence }) {
  const query = useQuery({
    queryKey: ["evidence", org, row.execution_id, row.run_id, row.finding_number],
    queryFn: async ({ signal }) => {
      if (row.execution_id) return { run: await api.timeline(row.execution_id, signal) };
      if (row.run_id && row.finding_number) {
        const result = await api.finding(row.run_id, row.finding_number, signal);
        const finding = result.findings[0];
        if (finding?.number === row.finding_number) return { finding };
      }
      throw new Error("Missing evidence");
    },
  });
  if (query.isError) return <p role="alert">Evidence unavailable.</p>;
  if (!query.data) return <p>Loading evidence…</p>;
  if (query.data.run)
    return <TimelinePanel data={query.data.run} name="Current execution timeline" />;
  const { finding } = query.data;
  return (
    <div className="summary">
      <small>Reconciliation run</small>
      <code>{row.run_id}</code>
      <p>
        {label(finding.kind)} · {finding.record_key}
      </p>
      <pre>{JSON.stringify(finding.evidence, null, 2)}</pre>
    </div>
  );
}

function Details({ api, membership, id }: Props & { id: string }) {
  const org = membership.organization.id;
  const cache = useQueryClient();
  const [before, setBefore] = useState(0);
  const [expanded, expand] = useState(0);
  const detail = useQuery({
    queryKey: ["incidents", org, "detail", id, before],
    queryFn: ({ signal }) => api.incident(id, before, signal),
    refetchInterval: 15000,
  });
  const item = detail.data;
  const mutation = useMutation({
    mutationFn: (action: IncidentAction) => {
      if (!item) throw new Error("Missing incident");
      return api.triage(item, action);
    },
    onSettled: () => cache.invalidateQueries({ queryKey: ["incidents", org] }),
  });
  if (detail.isError) return <p role="alert">Incident unavailable. Refresh or sign in again.</p>;
  if (!item) return <p className="empty">Loading incident…</p>;
  const canManage = membership.permissions.includes("incidents:manage");
  function move(value: number) {
    setBefore(value);
    expand(0);
  }
  return (
    <>
      <div className="heading line">
        <h2>
          <CircleAlert size={18} />
          {label(item.code)}
        </h2>
        <Status value={item.status} />
      </div>
      <div className="summary">
        <h3>
          {item.step_id ? label(item.step_id) : "Workflow"} <span>v{item.workflow_version}</span>
        </h3>
        <p>
          {label(item.severity)} · {item.connector?.toUpperCase() ?? "Workflow"} ·{" "}
          {label(item.category)}
        </p>
        <small>Workflow ID</small>
        <code>{item.workflow_id}</code>
        {item.last_alert_at && (
          <p className="failure">Last alert · {timestamp(item.last_alert_at)}</p>
        )}
        {canManage && item.status !== "resolved" && (
          <>
            <p>Resolving closes the incident without rerunning work. New occurrences reopen it.</p>
            <div className="actions">
              {item.status === "open" && (
                <button
                  type="button"
                  disabled={mutation.isPending}
                  onClick={() => mutation.mutate("acknowledge")}
                >
                  Acknowledge
                </button>
              )}
              <button
                type="button"
                className="primary"
                disabled={mutation.isPending}
                onClick={() => mutation.mutate("resolve")}
              >
                Resolve
              </button>
            </div>
          </>
        )}
        {mutation.error && (
          <p role="alert">
            {mutation.error instanceof ApiError && mutation.error.status === 409
              ? "Incident changed. Review the latest evidence before trying again."
              : "Could not update this incident."}
          </p>
        )}
      </div>
      {membership.permissions.includes("incidents:diagnose") && (
        <Diagnostics key={item.revision} api={api} incident={item} />
      )}
      <div className="heading line">
        <h2>Occurrences ({item.occurrence_count})</h2>
        {before > 0 && (
          <button type="button" onClick={() => move(0)}>
            Latest
          </button>
        )}
      </div>
      {item.occurrences.map((row) => (
        <div key={row.number}>
          <button
            type="button"
            className="run"
            aria-expanded={row.number === expanded}
            onClick={() => expand(row.number === expanded ? 0 : row.number)}
          >
            <span>
              <strong>
                {row.execution_id ? "Execution" : "Finding"} · #{row.number}
              </strong>
              <small>
                {row.execution_id
                  ? `${row.execution_id.slice(0, 8)} · generation ${row.generation}`
                  : `${row.run_id?.slice(0, 8)} · finding ${row.finding_number}`}
              </small>
              {row.alert && (
                <small>
                  Alert · {row.alert.threshold} in {row.alert.window_seconds}s
                </small>
              )}
            </span>
            <span>
              <small>{timestamp(row.seen_at)}</small>
              {expanded === row.number ? "Hide evidence" : "View evidence"}
            </span>
          </button>
          {expanded === row.number && (
            <>
              <Evidence api={api} org={org} row={row} />
              <RecoveryPanel
                api={api}
                membership={membership}
                incident={item}
                occurrence={row.number}
              />
            </>
          )}
        </div>
      ))}
      {item.next_before && (
        <div className="pagination">
          <button type="button" onClick={() => move(item.next_before ?? 0)}>
            Older occurrences
          </button>
        </div>
      )}
    </>
  );
}

export function Incidents({ api, membership }: Props) {
  const org = membership.organization.id;
  const [filter, setFilter] = useState("");
  const [pages, setPages] = useState<string[]>([]);
  const [selected, select] = useState("");
  const after = pages.at(-1) ?? "";
  const cache = useQueryClient();
  const list = useQuery({
    queryKey: ["incidents", org, "list", filter, after],
    queryFn: ({ signal }) => api.incidents(filter, after, signal),
    refetchInterval: 15000,
  });
  const metrics = useQuery({
    queryKey: ["incidents", org, "metrics"],
    queryFn: ({ signal }) => api.metrics(signal),
    refetchInterval: 60000,
  });
  const stats = metrics.data;
  const rows = list.data?.slice(0, 8) ?? [];
  const id = rows.find((row) => row.id === selected)?.id ?? rows[0]?.id;
  function move(next: string[]) {
    setPages(next);
    select("");
  }
  return (
    <main className="shell incidents">
      <div className="page-title line">
        <div>
          <h1>Incidents</h1>
          <p>Inspect grouped failures and reconciliation findings.</p>
        </div>
        {!membership.permissions.includes("incidents:manage") && (
          <span className="badge">View only</span>
        )}
      </div>
      {metrics.isError ? (
        <p role="alert">Metrics unavailable.</p>
      ) : (
        stats && (
          <div className="card metrics">
            <div>
              <small>Unresolved now</small>
              <strong>{stats.unresolved_incidents}</strong>
            </div>
            <div>
              <small>Ready to run</small>
              <strong>{stats.queue_depth}</strong>
            </div>
            <div>
              <small>Alerts · 24h</small>
              <strong>{stats.alerts}</strong>
            </div>
            <div>
              <small>Discrepancies · 24h</small>
              <strong>{stats.discrepancies}</strong>
            </div>
            <div>
              <small>Success · 24h</small>
              <strong>
                {stats.success_rate === null ? "—" : `${(stats.success_rate * 100).toFixed(1)}%`}
              </strong>
            </div>
          </div>
        )
      )}
      <div className="workspace">
        <section className="card" aria-label="Incident history">
          <div className="heading line">
            <h2>
              <Bell size={18} />
              Recent incidents
            </h2>
            <button
              className="icon"
              type="button"
              aria-label="Refresh incidents"
              onClick={() => cache.invalidateQueries({ queryKey: ["incidents", org] })}
            >
              <RefreshCw size={16} />
            </button>
          </div>
          <div className="filters">
            <select
              aria-label="Incident filter"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                move([]);
              }}
            >
              <option value="">All incidents</option>
              <option value="open">Open</option>
              <option value="acknowledged">Acknowledged</option>
              <option value="resolved">Resolved</option>
              <option value="alerted">With alerts</option>
            </select>
          </div>
          {list.isError ? (
            <p role="alert">Incidents unavailable. Refresh or sign in again.</p>
          ) : list.isPending ? (
            <p className="empty">Loading incidents…</p>
          ) : !rows.length ? (
            <p className="empty">No matching incidents</p>
          ) : (
            rows.map((row) => (
              <button
                key={row.id}
                className="run"
                type="button"
                aria-pressed={id === row.id}
                onClick={() => select(row.id)}
              >
                <span>
                  <strong>{label(row.code)}</strong>
                  <small>
                    {row.workflow_id.slice(0, 8)} · v{row.workflow_version} · {row.occurrence_count}
                    ×
                  </small>
                  {row.last_alert_at && <small className="failure">Alert raised</small>}
                </span>
                <span>
                  <Status value={row.status} />
                  <small>{timestamp(row.last_seen_at)}</small>
                </span>
              </button>
            ))
          )}
          <div className="line pagination">
            <button type="button" disabled={!pages.length} onClick={() => move(pages.slice(0, -1))}>
              Previous
            </button>
            <small>Page {pages.length + 1}</small>
            <button
              type="button"
              disabled={(list.data?.length ?? 0) <= 8}
              onClick={() => move([...pages, rows[7].id])}
            >
              Next
            </button>
          </div>
        </section>
        {list.isSuccess && id && (
          <section className="card detail" aria-label="Incident details">
            <Details key={id} id={id} api={api} membership={membership} />
          </section>
        )}
      </div>
    </main>
  );
}
