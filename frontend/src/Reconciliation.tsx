import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { label, timestamp } from "./format";
import { type Props, useList } from "./lists";

type Rule = {
  id: string;
  revision: number;
  definition: { name: string };
  next_due_at: string | null;
};
type Check = {
  id: string;
  revision: number;
  status: string;
  checked: number;
  discrepancies: number;
  created_at: string;
  error_code: string | null;
};
type Detail = Check & {
  findings: { number: number; record_key: string; kind: string; evidence: object }[];
  next_after: number | null;
};
const root = "reconciliation/rules";

function Findings({ api, membership, id }: { id: string } & Props) {
  const [after, more] = useState(0);
  const result = useQuery({
    queryKey: ["check", membership.organization.id, id, after],
    queryFn: ({ signal }) =>
      api.get<Detail>(`reconciliation/runs/${id}?limit=10&after=${after}`, signal),
    refetchInterval: (q) =>
      ["pending", "running"].includes(q.state.data?.status ?? "") ? 3000 : false,
  });
  if (result.isError) return <p role="alert">Evidence unavailable.</p>;
  if (result.isPending) return <p>Loading evidence…</p>;
  const run = result.data;
  return (
    <section className="stack">
      <h2>Findings · {label(run.status)}</h2>
      <code>{run.id}</code>
      <p>
        {run.checked} checked · {run.discrepancies} discrepancies
      </p>
      {run.error_code && <p role="alert">{label(run.error_code)}</p>}
      {run.findings.map((f) => (
        <details key={f.number}>
          <summary>
            {label(f.kind)} · {f.record_key}
          </summary>
          <pre>{JSON.stringify(f.evidence, null, 2)}</pre>
        </details>
      ))}
      {run.discrepancies > 0 && <p>Review the linked finding in Incidents to propose a repair.</p>}
      <div className="actions">
        {after > 0 && (
          <button type="button" onClick={() => more(0)}>
            First findings
          </button>
        )}
        {run.next_after !== null && (
          <button type="button" onClick={() => more(run.next_after ?? 0)}>
            More findings
          </button>
        )}
      </div>
    </section>
  );
}
function Checks(props: Props & { row: Rule }) {
  const path = `${root}/${props.row.id}/runs`;
  const list = useList<Check>(props, path, "before");
  const [id, choose] = useState("");
  const [key, reset] = useState(() => crypto.randomUUID());
  const run = useMutation({
    mutationFn: () => props.api.send<Check>(path, undefined, "POST", { "Idempotency-Key": key }),
    onSuccess: (row) => {
      choose(row.id);
      reset(crypto.randomUUID());
      list.refresh();
    },
  });
  return (
    <>
      <h2>Run history</h2>
      <div className="actions">
        {props.membership.permissions.includes("workflows:run") && (
          <button
            type="button"
            disabled={run.isPending}
            onClick={() => {
              if (window.confirm("Start a read-only reconciliation check?")) run.mutate();
            }}
          >
            Run check
          </button>
        )}
        <button type="button" onClick={() => list.refresh()}>
          Refresh runs
        </button>
      </div>
      {run.isError && (
        <p role="alert">Check unconfirmed. Refresh history or retry the same request.</p>
      )}
      {list.rows.map((row) => (
        <button type="button" key={row.id} onClick={() => choose(row.id)}>
          {timestamp(row.created_at)} · {label(row.status)} · {row.discrepancies} findings
        </button>
      ))}
      {list.footer}
      {id && <Findings {...props} key={id} id={id} />}
    </>
  );
}
export function Reconciliation(props: Props) {
  const list = useList<Rule>(props, root);
  const admin = props.membership.permissions.includes("workflows:publish");
  const [row, select] = useState<Rule>();
  const save = useMutation({
    mutationFn: async (text: string) => {
      const data = JSON.parse(text);
      return row
        ? props.api.send<Rule>(`${root}/${row.id}`, data, "PUT", {
            "Expected-Revision": String(row.revision),
          })
        : props.api.send<Rule>(root, data);
    },
    onSuccess: (data) => {
      select(data);
      list.refresh();
    },
  });
  return (
    <main className="shell manage">
      <div className="page-title">
        <h1>Reconciliation</h1>
        <p>Compare confirmed deliveries with destination records.</p>
      </div>
      <div className="workspace">
        <section className="card">
          <div className="heading line">
            <h2>Rules</h2>
            {admin && (
              <button
                type="button"
                onClick={() => {
                  select(undefined);
                  save.reset();
                }}
              >
                New rule
              </button>
            )}
          </div>
          {list.rows.map((item) => (
            <button
              type="button"
              className="run"
              key={item.id}
              aria-pressed={row?.id === item.id}
              onClick={() => {
                select(item);
                save.reset();
              }}
            >
              <strong>{item.definition.name}</strong>
              <small>r{item.revision}</small>
            </button>
          ))}
          {list.footer}
        </section>
        <div className="card stack summary">
          {admin ? (
            <form
              key={row ? row.id + row.revision : "new"}
              className="stack"
              onSubmit={(e) => {
                e.preventDefault();
                if (window.confirm("Save this reconciliation rule?"))
                  save.mutate(String(new FormData(e.currentTarget).get("definition")));
              }}
            >
              <label>
                Rule JSON
                <textarea
                  spellCheck={false}
                  rows={10}
                  name="definition"
                  required
                  defaultValue={JSON.stringify(
                    row?.definition ?? {
                      name: "Shipment check",
                      workflow_id: "",
                      workflow_version: 1,
                      step_id: "deliver_shipment",
                      comparison: { type: "shipment_delivery" },
                    },
                    null,
                    2,
                  )}
                />
              </label>
              <button type="submit" disabled={save.isPending}>
                Save rule
              </button>
              {save.isError && (
                <p role="alert">Check your rule, workflow version and current revision.</p>
              )}
            </form>
          ) : row ? (
            <pre>{JSON.stringify(row.definition, null, 2)}</pre>
          ) : (
            <p>Select a rule.</p>
          )}
          {row && (
            <>
              <p>
                {row.next_due_at ? `Next check · ${timestamp(row.next_due_at)}` : "Manual checks"}
              </p>
              <Checks key={row.id} {...props} row={row} />
            </>
          )}
        </div>
      </div>
    </main>
  );
}
