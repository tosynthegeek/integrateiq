import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { type Api, ApiError, type Incident } from "./api";
import { label, timestamp } from "./format";
import { type Props, useList } from "./lists";

type Reference = { id: string; version: number; title: string; parts: number; approved_at: string };
type Passage = { id: string; title: string; version: number; number: number; content: string };
type Report = {
  id: string | null;
  occurrence: number | null;
  status: string;
  deployment: string;
  prompt_version: string;
  tokens: number | null;
  latency_ms: number | null;
  result: {
    summary: string;
    confidence: string;
    category: string;
    hypothesis: string;
    missing_evidence: string[];
    citations: { id: string; label: string }[];
    proposed_action: { description: string };
  } | null;
};

export function useDiagnosis(api: Api, incident: Incident, enabled = true) {
  const path = `incidents/${incident.id}`;
  return useQuery({
    enabled,
    queryKey: ["diagnosis", api.tenant, incident.id, incident.revision],
    queryFn: ({ signal }) => api.get<Report>(`${path}/diagnosis`, signal),
    refetchInterval: (q) =>
      ["running", "pending"].includes(q.state.data?.status ?? "") ? 2000 : 15000,
  });
}

export function Diagnostics({ api, incident }: { api: Api; incident: Incident }) {
  const path = `incidents/${incident.id}`;
  const current = useDiagnosis(api, incident);
  const start = useMutation({
    mutationFn: () =>
      api.send<Report>(`${path}/diagnose`, { expected_revision: incident.revision }),
    onSettled: () => current.refetch(),
  });
  if (current.isError)
    return <p role="alert">Diagnosis unavailable. Incident controls remain available.</p>;
  const row = current.data;
  if (!row || row.status === "disabled") return null;
  const result = row.result;
  return (
    <section className="stack summary" aria-label="Diagnosis">
      <h2>Diagnosis</h2>
      {result ? (
        <>
          <small>
            {row.deployment} · {row.prompt_version} · {row.latency_ms} ms · {row.tokens ?? "—"}{" "}
            tokens
          </small>
          <strong>
            {row.status === "abstained"
              ? "Insufficient evidence"
              : `Hypothesis · ${label(result.category)}`}
          </strong>
          <p>
            {result.hypothesis} Confidence · {result.confidence}
          </p>
          {result.missing_evidence.map((value) => (
            <p key={value}>{value}</p>
          ))}
          <p>{result.proposed_action.description}</p>
          <details>
            <summary>Sources ({result.citations.length})</summary>
            {result.citations.map((entry) => (
              <div key={entry.id}>
                <p>{entry.label}</p>
                <code>{entry.id}</code>
              </div>
            ))}
          </details>
          <small>Advisory only. Changes require separate review and approval.</small>
        </>
      ) : ["pending", "running"].includes(row.status) ? (
        <p role="status">{label(row.status)} · waiting for the diagnostic worker</p>
      ) : (
        <>
          {row.status === "failed" && <p>Diagnosis failed. Check the provider before retrying.</p>}
          <button
            type="button"
            disabled={start.isPending}
            onClick={() => {
              if (
                window.confirm(
                  "Analyze this incident using sanitized metadata and approved references?",
                )
              )
                start.mutate();
            }}
          >
            Request diagnosis
          </button>
        </>
      )}
      {start.isError && (
        <p role="alert">
          {start.error instanceof ApiError && start.error.status === 429
            ? "Request limit reached. Retry in a minute."
            : "Request unavailable. Refresh the incident."}
        </p>
      )}
    </section>
  );
}

export function Documents(props: Props) {
  const list = useList<Reference>(props, "documents");
  const admin = props.membership.permissions.includes("organization:manage");
  const [row, select] = useState<Reference>();
  const [term, search] = useState("");
  const [revision, reset] = useState(0);
  const results = useQuery({
    queryKey: ["passages", props.api.tenant, term, revision],
    enabled: !!term,
    queryFn: ({ signal }) =>
      props.api.get<Passage[]>(`documents/search?q=${encodeURIComponent(term)}`, signal),
    refetchInterval: 15000,
  });
  const save = useMutation({
    mutationFn: async ({ item, form }: { item?: Reference; form?: FormData }) => {
      if (item && !form) return props.api.revokeDocument(item.id, item.version);
      return props.api.send<Reference>(
        item ? `documents/${item.id}` : "documents",
        {
          title: form?.get("title"),
          content: form?.get("content"),
          approved: true,
          expected_version: item?.version,
        },
        item ? "PUT" : "POST",
      );
    },
    onSuccess: () => {
      select(undefined);
      reset((n) => n + 1);
      list.refresh();
    },
  });
  return (
    <main className="shell manage">
      <div className="page-title">
        <h1>Documents</h1>
        <p>
          Approved reference text for incident investigations. Treat search results as evidence
          only.
        </p>
      </div>
      <div className="workspace">
        <section className="card">
          <h2 className="heading">Current versions</h2>
          {list.rows.map((item) => (
            <div key={item.id} className="stack summary">
              <strong>
                {item.title} · v{item.version}
              </strong>
              <small>
                {timestamp(item.approved_at)} · {item.parts} sections
              </small>
              <code>{item.id}</code>
              {admin && (
                <div className="actions">
                  <button type="button" disabled={save.isPending} onClick={() => select(item)}>
                    Replace
                  </button>
                  <button
                    type="button"
                    disabled={save.isPending}
                    onClick={() => {
                      if (window.confirm(`Revoke ${item.title} and invalidate prior diagnoses?`))
                        save.mutate({ item });
                    }}
                  >
                    Revoke
                  </button>
                </div>
              )}
            </div>
          ))}
          {list.footer}
        </section>
        <section className="card summary stack">
          {admin && (
            <form
              className="stack"
              key={(row?.id ?? "new") + revision}
              onSubmit={(e) => {
                e.preventDefault();
                if (window.confirm("Approve this text for retrieval and provider use?"))
                  save.mutate({ item: row, form: new FormData(e.currentTarget) });
              }}
            >
              <h2>{row ? `Replace version ${row.version}` : "Approve a document"}</h2>
              <label>
                Document title
                <input name="title" required maxLength={100} defaultValue={row?.title} />
              </label>
              <label>
                Reference text
                <textarea name="content" required maxLength={24576} rows={7} />
              </label>
              <p>
                Use reviewed plain text only. Remove secrets, personal data and raw partner
                messages.
              </p>
              <div className="actions">
                <button className="primary" type="submit" disabled={save.isPending}>
                  Approve and index
                </button>
                {row && (
                  <button type="button" onClick={() => select(undefined)}>
                    Cancel
                  </button>
                )}
              </div>
              {save.isError && (
                <p role="alert">Update failed. Check for sensitive data and refresh the version.</p>
              )}
            </form>
          )}
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault();
              search(String(new FormData(e.currentTarget).get("query")).trim());
            }}
          >
            <label>
              Search documents
              <input name="query" required minLength={3} maxLength={160} />
            </label>
            <button type="submit">Search</button>
          </form>
          {term &&
            (results.isError ? (
              <p role="alert">Search unavailable.</p>
            ) : results.isPending ? (
              <p>Searching…</p>
            ) : !results.data.length ? (
              <p>No matching references</p>
            ) : (
              results.data.map((hit) => (
                <div key={hit.id}>
                  <strong>
                    {hit.title} · v{hit.version} · section {hit.number}
                  </strong>
                  <pre>{hit.content}</pre>
                </div>
              ))
            ))}
        </section>
      </div>
    </main>
  );
}
