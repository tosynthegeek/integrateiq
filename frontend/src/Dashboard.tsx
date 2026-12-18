import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ChevronLeft,
  ChevronRight,
  ListFilter,
  Play,
  RefreshCw,
  Rows3,
} from "lucide-react";
import { useRef, useState } from "react";
import { type Api, ApiError, type Membership } from "./api";
import { active, statuses, timestamp } from "./format";
import { PaymentDialog } from "./PaymentDialog";
import { RunActions } from "./RunActions";
import { Status, TimelinePanel } from "./Timeline";

const pageSize = 8;
export function Dashboard({
  api,
  membership,
  initial,
}: {
  api: Api;
  membership: Membership;
  initial: string;
}) {
  const org = membership.organization.id;
  const [status, setStatus] = useState("");
  const [workflow, setWorkflow] = useState("");
  const [pages, setPages] = useState<string[]>([]);
  const [selected, setSelected] = useState(initial);
  const [checking, setChecking] = useState(false);
  const panel = useRef<HTMLElement>(null);
  const canRun = membership.permissions.includes("workflows:run");
  const catalog = useQuery({
    queryKey: ["catalog", org],
    queryFn: ({ signal }) => api.catalog(signal),
  });
  const manual = catalog.data?.filter((w) => w.trigger === "manual" && w.payment_only) ?? [];
  const name = (id: string) =>
    catalog.data?.find((w) => w.id === id)?.name ?? `Workflow ${id.slice(0, 8)}`;
  const after = pages.at(-1) ?? "";
  const history = useQuery({
    queryKey: ["history", org, workflow, status, after],
    queryFn: ({ signal }) =>
      api.history({ workflow_id: workflow, status, after, limit: String(pageSize + 1) }, signal),
    refetchInterval: (query) =>
      query.state.data?.some((run) => active(run.status)) ? 2500 : 15000,
  });
  const rows = history.data?.slice(0, pageSize) ?? [];
  const current = selected || rows[0]?.id;
  const details = useQuery({
    queryKey: ["timeline", org, current],
    enabled: !!current,
    queryFn: ({ signal }) => api.timeline(current, signal),
    refetchInterval: (query) =>
      query.state.data && active(query.state.data.status) ? 2000 : false,
  });
  function move(cursors: string[] = []) {
    setPages(cursors);
    setSelected("");
  }
  function refresh() {
    catalog.refetch();
    history.refetch();
    if (current) details.refetch();
  }
  if (
    [catalog.error, history.error, details.error].some(
      (error) => error instanceof ApiError && [401, 403, 404].includes(error.status),
    )
  ) {
    return (
      <main className="shell">
        <p role="alert">Access unavailable. Sign out and check your organization or token.</p>
      </main>
    );
  }
  return (
    <main className="shell">
      <div className="page-title line">
        <div>
          <h1>Executions</h1>
          <p>Run payment checks and inspect each attempt.</p>
        </div>
        {canRun ? (
          <button
            type="button"
            className="primary"
            onClick={() => setChecking(true)}
            disabled={!manual.length || catalog.isError}
          >
            <Play size={16} />
            Run payment check
          </button>
        ) : (
          <span className="badge">View only</span>
        )}
      </div>
      {catalog.isError && <p role="alert">Workflows unavailable. Refresh or sign in again.</p>}
      {canRun && catalog.isSuccess && !manual.length && (
        <p className="notice">
          Publish a payment-only workflow with a manual trigger to run a payment check here.
        </p>
      )}
      <div className="workspace">
        <section className="card" aria-label="Execution history">
          <div className="heading line">
            <h2>
              <Rows3 size={18} />
              Run history
            </h2>
            <button
              type="button"
              className="icon"
              aria-label="Refresh"
              title="Refresh"
              onClick={refresh}
            >
              <RefreshCw size={16} className={history.isFetching ? "spin" : ""} />
            </button>
          </div>
          <div className="filters">
            <ListFilter size={16} />
            <select
              aria-label="Workflow filter"
              value={workflow}
              onChange={(e) => {
                setWorkflow(e.target.value);
                move();
              }}
            >
              <option value="">All workflows</option>
              {catalog.data?.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name} · {w.id.slice(0, 8)}
                </option>
              ))}
            </select>
            <select
              aria-label="Status filter"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                move();
              }}
            >
              <option value="">All statuses</option>
              {Object.entries(statuses).map(([key, value]) => (
                <option value={key} key={key}>
                  {value}
                </option>
              ))}
            </select>
          </div>
          {history.isError && (
            <p role="alert">Could not refresh history. Refresh or sign in again.</p>
          )}
          {history.isPending && <p className="empty">Loading history…</p>}
          {history.isSuccess && !rows.length && (
            <div className="empty">
              <Activity size={26} />
              <strong>
                {status || workflow || after ? "No matching executions" : "No executions yet"}
              </strong>
              {status || workflow || after
                ? "Try a different filter or page."
                : "New runs will appear here."}
            </div>
          )}
          {rows.map((run) => (
            <button
              type="button"
              className="run"
              key={run.id}
              aria-pressed={current === run.id}
              onClick={() => {
                setSelected(run.id);
                if (window.matchMedia("(max-width: 850px)").matches) {
                  panel.current?.scrollIntoView({ block: "start" });
                }
              }}
            >
              <span>
                <strong>{name(run.workflow_id)}</strong>
                <small>
                  <code>{run.id.slice(0, 8)}</code> · v{run.workflow_version}
                </small>
              </span>
              <span>
                {/* The two queries poll separately. Show one snapshot for the open run. */}
                <Status value={details.data?.id === run.id ? details.data.status : run.status} />
                <small>{timestamp(run.created_at)}</small>
              </span>
            </button>
          ))}
          <div className="pagination line">
            <small>Page {pages.length + 1}</small>
            <div className="actions">
              <button
                type="button"
                className="icon"
                aria-label="Previous page"
                disabled={!pages.length}
                onClick={() => move(pages.slice(0, -1))}
              >
                <ChevronLeft size={16} />
              </button>
              <button
                type="button"
                className="icon"
                aria-label="Next page"
                disabled={(history.data?.length ?? 0) <= pageSize}
                onClick={() => move([...pages, rows[pageSize - 1].id])}
              >
                <ChevronRight size={16} />
              </button>
            </div>
          </div>
        </section>
        <section
          ref={panel}
          className="card detail"
          aria-label="Execution details"
          aria-live="polite"
        >
          <div className="heading line">
            <h2>
              <Activity size={19} />
              Execution timeline
            </h2>
            {details.data && <Status value={details.data.status} />}
          </div>
          {details.isError && (
            <p role="alert">Could not load the latest timeline. Refresh or sign in again.</p>
          )}
          {!current ? (
            <div className="empty">Select a run to inspect its timeline.</div>
          ) : details.data ? (
            <>
              <TimelinePanel data={details.data} name={name(details.data.workflow_id)} />
              <RunActions
                key={details.data.id + details.data.generation + details.data.status}
                data={details.data}
                api={api}
                membership={membership}
                accepted={(id) => {
                  setSelected(id);
                  history.refetch();
                  if (id === current) details.refetch();
                }}
              />
            </>
          ) : (
            details.isPending && <p className="empty">Loading timeline…</p>
          )}
        </section>
      </div>
      {checking && (
        <PaymentDialog
          api={api}
          workflows={manual}
          close={() => setChecking(false)}
          accepted={(id) => {
            setChecking(false);
            setStatus("");
            setWorkflow("");
            setPages([]);
            setSelected(id);
            history.refetch();
          }}
        />
      )}
    </main>
  );
}
