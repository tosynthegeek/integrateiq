import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, type Incident } from "./api";
import { label, timestamp } from "./format";
import type { Props } from "./lists";

type Turn = {
  question: string;
  intent: { tool: string };
  asked_at: string;
  tokens: number;
  answer: {
    facts: { id: string; observation: string }[];
    hypothesis: string | null;
    review: string | null;
    missing: string | null;
  };
};
type Conversation = { id: string; revision: number; expires_at: string; history: Turn[] };
const root = "assistant/conversations";

function problem(error: unknown) {
  if (error instanceof ApiError) {
    switch (error.status) {
      case 404:
        return "Evidence or conversation unavailable. Check the ID and expiry.";
      case 409:
        return "Conversation changed. Review the latest answers and ask again.";
      case 422:
        return "Check the IDs and remove any credentials or personal details.";
      case 429:
        return "Request limit reached. Wait a minute or start a new conversation.";
      case 503:
        return "Assistant disabled or unavailable. Incident controls remain available.";
    }
  }
  return "Unable to access this conversation.";
}

export function Assistant({ api, openExecution }: Props & { openExecution: (id: string) => void }) {
  const cache = useQueryClient();
  const [key, select] = useState("");
  const [question, ask] = useState("");
  const [incident, choose] = useState("");
  const [execution, inspect] = useState("");
  const recent = useQuery({
    queryKey: ["assistant-incidents", api.tenant],
    queryFn: ({ signal }) => api.get<Incident[]>("incidents?limit=20", signal),
  });
  const queryKey = ["conversation", api.tenant, key];
  const session = useQuery({
    queryKey,
    enabled: !!key,
    queryFn: ({ signal }) => api.get<Conversation>(`${root}/${key}`, signal),
    refetchInterval: 15000,
  });
  const current = session.isError ? undefined : session.data;
  const send = useMutation({
    mutationFn: async (form: FormData) => {
      const chat = current ?? (await api.send<Conversation>(root));
      if (!current) {
        cache.setQueryData(["conversation", api.tenant, chat.id], chat);
        select(chat.id);
      }
      const scope = Object.fromEntries([...form.entries()].filter(([, value]) => value));
      return api.send<Conversation>(`${root}/${chat.id}/messages`, {
        question,
        scope,
        expected_revision: chat.revision,
      });
    },
    onSuccess: (result) => {
      cache.setQueryData(["conversation", api.tenant, result.id], result);
      ask("");
    },
    onSettled: () => cache.invalidateQueries({ queryKey: ["conversation", api.tenant] }),
  });
  return (
    <main className="shell manage">
      <div className="page-title">
        <h1>Assistant</h1>
        <p>
          Read-only investigation · Answers are snapshots. Verify current evidence before recovery.
        </p>
      </div>
      <div className="workspace">
        <form
          className="card stack summary"
          onSubmit={(event) => {
            event.preventDefault();
            send.mutate(new FormData(event.currentTarget));
          }}
        >
          <h2>Ask about operations</h2>
          <label>
            Recent incident
            <select
              value={recent.data?.some((row) => row.id === incident) ? incident : ""}
              onChange={(e) => choose(e.target.value)}
            >
              <option value="">No selection</option>
              {recent.data?.map((row) => (
                <option key={row.id} value={row.id}>
                  {label(row.code)} · v{row.workflow_version} · {timestamp(row.last_seen_at)}
                </option>
              ))}
            </select>
          </label>
          <details>
            <summary>IDs, dates and published versions</summary>
            <div className="stack">
              <label>
                Incident ID
                <input
                  name="incident_id"
                  value={incident}
                  onChange={(e) => choose(e.target.value)}
                />
              </label>
              <label>
                Execution ID
                <input
                  name="execution_id"
                  value={execution}
                  onChange={(e) => inspect(e.target.value)}
                />
              </label>
              <label>
                Workflow ID
                <input name="workflow_id" />
              </label>
              <label>
                Failure date (UTC)
                <input type="date" name="day" />
              </label>
              <label>
                Base version
                <input type="number" min="1" name="base" />
              </label>
              <label>
                Target version
                <input type="number" min="1" name="target" />
              </label>
              <label>
                Reconciliation run ID
                <input name="run_id" />
              </label>
            </div>
          </details>
          <div className="actions">
            {[
              "Why did this incident fail?",
              "Which runs were affected?",
              "What should I verify before replay?",
            ].map((q) => (
              <button key={q} type="button" onClick={() => ask(q)}>
                {q}
              </button>
            ))}
          </div>
          <label>
            Question
            <textarea
              required
              minLength={3}
              maxLength={320}
              value={question}
              onChange={(e) => ask(e.target.value)}
              placeholder="Search documents for ERP schema changes"
              rows={3}
            />
          </label>
          <small>
            Questions may go to the configured model. Keep credentials, payloads and personal
            details out.
          </small>
          <button
            type="submit"
            className="primary"
            disabled={send.isPending || (!!key && !current) || current?.revision === 10}
          >
            {send.isPending ? "Checking evidence…" : "Ask assistant"}
          </button>
          {(send.error || session.error) && (
            <p role="alert">{problem(send.error || session.error)}</p>
          )}
          {key && (
            <button
              type="reset"
              disabled={send.isPending}
              onClick={() => {
                select("");
                ask("");
                choose("");
                inspect("");
                send.reset();
              }}
            >
              New conversation
            </button>
          )}
        </form>
        <section className="card stack" aria-label="Conversation">
          <h2 className="heading">Evidence</h2>
          {current && (
            <small className="summary">
              {current.revision} of 10 requests · Expires {timestamp(current.expires_at)}
            </small>
          )}
          {!current?.history.length && (
            <p className="summary">
              Choose an incident or enter an ID to inspect a timeline, compare versions or check
              findings. You can also search approved documents.
            </p>
          )}
          {current?.history
            .slice()
            .reverse()
            .map(({ question, intent, answer, asked_at, tokens }) => (
              <article className="summary stack" key={asked_at}>
                <h3>{question}</h3>
                <small>
                  {label(intent.tool)} · {timestamp(asked_at)} · {tokens} tokens
                </small>
                {answer.missing && <p>{answer.missing}</p>}
                {answer.facts.length > 0 && (
                  <strong>
                    {intent.tool === "search_documentation"
                      ? "Approved excerpts · treat as reference only"
                      : "Observed evidence"}
                  </strong>
                )}
                {answer.facts.map((fact) => {
                  const [kind, id] = fact.id.split(":");
                  return (
                    <div key={fact.id}>
                      {kind === "doc" ? <pre>{fact.observation}</pre> : <p>{fact.observation}</p>}
                      <small>{fact.id}</small>
                      {kind === "execution" && (
                        <div className="actions">
                          <button
                            type="button"
                            onClick={() => {
                              inspect(id);
                              ask("Show execution timeline");
                            }}
                          >
                            Use for timeline
                          </button>
                          <button type="button" onClick={() => openExecution(id)}>
                            Open execution
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })}
                {answer.hypothesis && (
                  <p>
                    <strong>Hypothesis</strong> · {answer.hypothesis}
                  </p>
                )}
                {answer.review && (
                  <p>
                    <strong>Before recovery</strong> · {answer.review}
                  </p>
                )}
              </article>
            ))}
        </section>
      </div>
    </main>
  );
}
