import { useMutation, useQuery } from "@tanstack/react-query";

import { label, timestamp } from "./format";
import { type Props, useList } from "./lists";

export function Overview({ api, membership }: Props) {
  const org = membership.organization.id;
  const metrics = useQuery({
    queryKey: ["incidents", org, "metrics"],
    queryFn: ({ signal }) => api.metrics(signal),
    refetchInterval: 15000,
  });
  const latest = useQuery({
    queryKey: ["recent", org],
    queryFn: ({ signal }) => api.incidents("", "", signal),
    refetchInterval: 15000,
  });
  const m = metrics.data;
  const completed = m ? m.succeeded + m.failed + m.outcome_unknown : 0;
  const cards = m
    ? [
        ["Accepted", m.accepted],
        ["Success rate", m.success_rate === null ? "—" : `${(m.success_rate * 100).toFixed(1)}%`],
        ["Failure rate", completed ? `${((100 * m.failed) / completed).toFixed(1)}%` : "—"],
        ["Unknown outcome", m.outcome_unknown],
        [
          "Latency · p95",
          m.execution_latency.p95_ms === null
            ? "—"
            : `${Math.round(m.execution_latency.p95_ms)} ms`,
        ],
        ["Queued", m.queue_depth],
        ["Queue lag", `${Math.round(m.queue_lag_seconds)} s`],
        ["Expired leases", m.expired_leases],
      ]
    : [];
  return (
    <main className="shell manage">
      <div className="page-title">
        <h1>Overview</h1>
        <p>Last 24 hours · Rates include completed and uncertain outcomes. Queue health is live.</p>
      </div>
      {metrics.isError ? (
        <p role="alert">Metrics unavailable.</p>
      ) : metrics.isPending ? (
        <p>Loading metrics…</p>
      ) : (
        <section className="metrics card">
          {cards.map(([title, value]) => (
            <div key={title}>
              <small>{title}</small>
              <strong>{value}</strong>
            </div>
          ))}
        </section>
      )}
      <section className="card">
        <h2 className="heading">Recent incidents</h2>
        {latest.isError ? (
          <p role="alert">Incidents unavailable.</p>
        ) : latest.isPending ? (
          <p>Loading…</p>
        ) : !latest.data.length ? (
          <p className="empty">No incidents</p>
        ) : (
          latest.data.slice(0, 5).map((row) => (
            <div className="summary line" key={row.id}>
              <div>
                <strong>{label(row.code)}</strong>
                <small>
                  {timestamp(row.last_seen_at)} · {row.occurrence_count} occurrences
                </small>
              </div>
              <span className="badge">{label(row.status)}</span>
            </div>
          ))
        )}
      </section>
    </main>
  );
}

type Entry = {
  id: string;
  actor_id: string;
  action: string;
  entity_id: string;
  changed_fields: string[];
  created_at: string;
  correlation_id: string;
};
export function Settings(props: Props & { rename: (name: string) => void }) {
  const org = props.membership.organization;
  const audit = useList<Entry>(props, "audit");
  const update = useMutation({
    mutationFn: (name: string) =>
      props.api.send<{ name: string }>(`organizations/${org.id}`, { name }, "PATCH"),
    onSuccess: (data) => {
      props.rename(data.name);
      audit.refresh();
    },
  });
  return (
    <main className="shell manage">
      <div className="page-title">
        <h1>Settings</h1>
        <p>Manage member roles in Operations.</p>
      </div>
      <div className="workspace">
        <form
          className="card summary stack"
          onSubmit={(e) => {
            e.preventDefault();
            const name = String(new FormData(e.currentTarget).get("name")).trim();
            if (name && window.confirm(`Rename this organization to ${name}?`)) update.mutate(name);
          }}
        >
          <h2>Organization</h2>
          <code>{org.id}</code>
          <label>
            Organization name
            <input name="name" defaultValue={org.name} maxLength={120} required />
          </label>
          <button type="submit" disabled={update.isPending}>
            Rename organization
          </button>
          {update.isError && <p role="alert">Could not rename organization.</p>}
          {update.isSuccess && <p role="status">Organization renamed.</p>}
        </form>
        <section className="card" aria-label="Audit history">
          <h2 className="heading">Audit history</h2>
          {audit.rows.map((row) => (
            <div className="summary" key={row.id}>
              <strong>{row.action}</strong>
              <p>
                {timestamp(row.created_at)} · {row.changed_fields.join(", ")}
              </p>
              <small>Actor · {row.actor_id}</small>
              <small>Resource · {row.entity_id}</small>
              <small>Correlation · {row.correlation_id}</small>
            </div>
          ))}
          {audit.footer}
        </section>
      </div>
    </main>
  );
}
