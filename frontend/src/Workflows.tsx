import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { type Api, ApiError, type Workflow } from "./api";
import { timestamp } from "./format";
import { type Props, useList } from "./lists";

type Row = { id: string; name: string; draft_revision: number; published_version: number };
type Draft = Row & { draft: object | null };
type Version = { version: number; draft_revision: number; published_at: string };
const pretty = (value: unknown) => JSON.stringify(value, null, 2);
const parse = (text: string): Record<string, unknown> => {
  const obj = JSON.parse(text, (_key, value) => {
    if (typeof value === "number" && !Number.isSafeInteger(value)) throw new SyntaxError();
    return value;
  });
  if (!obj || Array.isArray(obj) || typeof obj !== "object") throw new SyntaxError();
  return obj;
};
function explain(error: Error) {
  if (error instanceof SyntaxError)
    return "Enter a JSON object with safe whole numbers. Use strings for decimals.";
  if (error instanceof ApiError && error.status === 409)
    return "Revision conflict. Reload and review the current version.";
  if (error instanceof ApiError && error.status === 422)
    return "Check the definition, input, connection revisions and fixtures.";
  return "Request failed. Check your access and refresh the current state.";
}

function History({ api, id, version }: { api: Api; id: string; version: number }) {
  const [before, setBefore] = useState<number>();
  const [selected, select] = useState<number>();
  const path = `workflows/${id}/versions`;
  const list = useQuery({
    queryKey: [path, api.tenant, before, version],
    queryFn: ({ signal }) =>
      api.get<Version[]>(`${path}?limit=11${before ? `&before=${before}` : ""}`, signal),
  });
  const item = useQuery({
    queryKey: [path, api.tenant, selected],
    enabled: !!selected,
    queryFn: ({ signal }) => api.get<{ definition: object }>(`${path}/${selected}`, signal),
  });
  return (
    <section className="stack">
      <h2>Version history</h2>
      {list.isError ? (
        <p role="alert">History unavailable.</p>
      ) : list.isPending ? (
        <p>Loading…</p>
      ) : !list.data.length ? (
        <p>Unpublished</p>
      ) : (
        list.data.slice(0, 10).map((row) => (
          <button type="button" key={row.version} onClick={() => select(row.version)}>
            Version {row.version} · draft {row.draft_revision} · {timestamp(row.published_at)}
          </button>
        ))
      )}
      <div className="actions">
        {before && (
          <button type="button" onClick={() => setBefore(undefined)}>
            Latest
          </button>
        )}
        {list.data?.[10] && (
          <button type="button" onClick={() => setBefore(list.data[9].version)}>
            Older
          </button>
        )}
      </div>
      {selected &&
        (item.isError ? (
          <p role="alert">Version unavailable.</p>
        ) : item.data ? (
          <details open>
            <summary>Published version {selected}</summary>
            <pre>{pretty(item.data.definition)}</pre>
          </details>
        ) : (
          <p>Loading…</p>
        ))}
    </section>
  );
}

function Editor({ api, initial, changed }: { api: Api; initial: Draft; changed: () => void }) {
  const [draft, setDraft] = useState(initial);
  const path = `workflows/${draft.id}/`;
  const [text, setText] = useState(
    pretty(initial.draft ?? { trigger: { type: "manual" }, steps: [] }),
  );
  const [sample, setSample] = useState(pretty({ event: {}, fixtures: {} }));
  const dirty = !draft.draft || text !== pretty(draft.draft);
  const action = useMutation({
    mutationFn: async (op: "save" | "validate" | "dry-run" | "publish") => {
      const revision = { expected_revision: draft.draft_revision };
      if (op === "save") {
        const result = await api.send<Draft>(
          `${path}draft`,
          { ...revision, definition: parse(text) },
          "PUT",
        );
        setDraft(result);
        setText(pretty(result.draft));
        changed();
        return "Draft saved.";
      }
      if (op === "publish") {
        const result = await api.send<Version>(path + op, revision);
        setDraft({ ...draft, published_version: result.version });
        changed();
        return `Published version ${result.version}.`;
      }
      if (op === "validate") {
        await api.send(path + op, revision);
        return "Draft valid.";
      }
      const preview = await api.send<{ id: string; status: string }[]>(path + op, {
        ...parse(sample),
        ...revision,
      });
      return preview.map((step) => `${step.id} · ${step.status}`).join("\n");
    },
  });
  return (
    <section className="card summary stack">
      <h2>
        {draft.name} · draft {draft.draft_revision}
      </h2>
      <code>{draft.id}</code>
      <fieldset disabled={action.isPending} className="stack">
        <label>
          Definition JSON
          <textarea
            rows={14}
            spellCheck={false}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              action.reset();
            }}
          />
        </label>
        <small>
          Use the definition object with trigger, steps, mappings and connection revisions. Keep
          credentials out of workflows.
        </small>
        <div className="actions">
          <button
            type="button"
            disabled={!dirty}
            onClick={() => {
              if (window.confirm("Save a new draft revision?")) action.mutate("save");
            }}
          >
            Save draft
          </button>
          <button type="button" disabled={dirty} onClick={() => action.mutate("validate")}>
            Validate
          </button>
        </div>
        <label>
          Preview JSON
          <textarea
            rows={6}
            spellCheck={false}
            value={sample}
            onChange={(e) => {
              setSample(e.target.value);
              action.reset();
            }}
          />
        </label>
        <small>Include an event and fixtures for read steps. Preview uses no partner calls.</small>
        <div className="actions">
          <button type="button" disabled={dirty} onClick={() => action.mutate("dry-run")}>
            Dry run
          </button>
          <button
            className="primary"
            type="button"
            disabled={dirty}
            onClick={() => {
              if (window.confirm(`Publish draft ${draft.draft_revision} for future runs?`))
                action.mutate("publish");
            }}
          >
            Publish
          </button>
        </div>
      </fieldset>
      {action.isPending && <p>Checking…</p>}
      {action.isError && <p role="alert">{explain(action.error)}</p>}
      {action.data && <pre role="status">{action.data}</pre>}
      <History
        api={api}
        id={draft.id}
        version={draft.published_version}
        key={draft.published_version}
      />
    </section>
  );
}

function Drafts(props: Props) {
  const list = useList<Row>(props, "workflows");
  const [selection, select] = useState({ id: "", serial: 0 });
  const open = (id: string) => select({ id, serial: selection.serial + 1 });
  const create = useMutation({
    mutationFn: (name: string) => props.api.send<Draft>("workflows", { name }),
    onSuccess: (row) => {
      open(row.id);
      list.refresh();
    },
  });
  const draft = useQuery({
    queryKey: ["draft", props.membership.organization.id, selection],
    enabled: !!selection.id,
    queryFn: ({ signal }) => props.api.get<Draft>(`workflows/${selection.id}`, signal),
  });
  return (
    <div className="workspace">
      <section className="card">
        <form
          className="summary stack"
          onSubmit={(e) => {
            e.preventDefault();
            const name = String(new FormData(e.currentTarget).get("name")).trim();
            if (name && window.confirm(`Create workflow ${name}?`)) create.mutate(name);
          }}
        >
          <label>
            Workflow name
            <input name="name" maxLength={120} required />
          </label>
          <button type="submit" disabled={create.isPending}>
            Create workflow
          </button>
          {create.isError && <p role="alert">{explain(create.error)}</p>}
        </form>
        {list.rows.map((row) => (
          <button
            type="button"
            className="run"
            key={row.id}
            aria-pressed={row.id === selection.id}
            onClick={() => open(row.id)}
          >
            <strong>{row.name}</strong>
            <small>
              Draft {row.draft_revision} · v{row.published_version}
            </small>
          </button>
        ))}
        {list.footer}
      </section>
      {!selection.id ? (
        <p className="card empty">Select or create a workflow.</p>
      ) : draft.isError ? (
        <p role="alert">Draft unavailable.</p>
      ) : draft.data ? (
        <Editor
          key={selection.serial}
          api={props.api}
          initial={draft.data}
          changed={() => list.refresh()}
        />
      ) : (
        <p>Loading draft…</p>
      )}
    </div>
  );
}

function Manual({ api, membership, accepted }: Props & { accepted: (id: string) => void }) {
  const catalog = useQuery({
    queryKey: ["catalog", membership.organization.id],
    queryFn: ({ signal }) => api.catalog(signal),
  });
  const workflows = catalog.data?.filter((row) => row.trigger === "manual") ?? [];
  const [choice, choose] = useState("");
  const [input, setInput] = useState("{}");
  const [retry, retain] = useState<{
    workflow: Workflow;
    event: string;
    key: string;
  }>();
  const [invalid, setInvalid] = useState(false);
  const run = useMutation({
    mutationFn: async (payload: NonNullable<typeof retry>) =>
      api.submit(payload.workflow, payload.event, payload.key),
    onSuccess: (result) => accepted(result.execution_id),
    onError: (err) => {
      if (err instanceof ApiError && err.status < 500) retain(undefined);
    },
  });
  return (
    <form
      className="card summary stack"
      onSubmit={(e) => {
        e.preventDefault();
        if (retry) {
          run.mutate(retry);
          return;
        }
        const workflow = workflows.find((row) => `${row.id}-${row.version}` === choice);
        if (!workflow) return;
        try {
          // Preserve the exact text for server-side duplicate key and integer checks.
          parse(input);
          const event = input;
          setInvalid(false);
          if (
            window.confirm(
              `Run ${workflow.name} v${workflow.version} with this event? This may write to external systems.`,
            )
          ) {
            const payload = { workflow, event, key: crypto.randomUUID() };
            retain(payload);
            run.mutate(payload);
          }
        } catch {
          setInvalid(true);
        }
      }}
    >
      <h2>Manual run</h2>
      {catalog.isError ? (
        <p role="alert">Published workflows unavailable.</p>
      ) : catalog.isPending ? (
        <p>Loading…</p>
      ) : !workflows.length ? (
        <p>No manual workflows published.</p>
      ) : null}
      <label>
        Published workflow
        <select required value={choice} disabled={!!retry} onChange={(e) => choose(e.target.value)}>
          <option value="">Choose a version</option>
          {workflows.map((row) => (
            <option key={row.id} value={`${row.id}-${row.version}`}>
              {row.name} · v{row.version}
            </option>
          ))}
        </select>
      </label>
      <label>
        Event JSON
        <textarea
          required
          spellCheck={false}
          rows={5}
          disabled={!!retry}
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
      </label>
      <button type="submit" className="primary" disabled={run.isPending || !choice}>
        {retry ? "Retry same submission" : "Run workflow"}
      </button>
      {invalid && (
        <p role="alert">Enter a JSON object with safe whole numbers. Use strings for decimals.</p>
      )}
      {run.isError && (
        <p role="alert">
          {retry ? "Response unavailable. Retry with the original key." : explain(run.error)}
        </p>
      )}
    </form>
  );
}

export function Workflows(props: Props & { accepted: (id: string) => void }) {
  return (
    <main className="shell manage">
      <div className="page-title">
        <h1>Workflows</h1>
        <p>Run a published version or prepare a revision.</p>
      </div>
      <Manual {...props} />
      {props.membership.permissions.includes("workflows:publish") && <Drafts {...props} />}
    </main>
  );
}
