import { Check, Clock3, Minus, X } from "lucide-react";
import type { Timeline } from "./api";
import { active, label, stepStatuses, timestamp } from "./format";

export function Status({ value }: { value: string }) {
  return <span className={`badge ${value}`}>{stepStatuses[value] ?? label(value)}</span>;
}

export function TimelinePanel({ data, name }: { data: Timeline; name: string }) {
  return (
    <>
      <div className="summary">
        <h3>
          {name} <span>v{data.workflow_version}</span>
        </h3>
        <p>
          {label(data.trigger)} · {timestamp(data.created_at)} · {data.retry_count}{" "}
          {data.retry_count === 1 ? "retry" : "retries"}
        </p>
        {data.cancel_requested && active(data.status) && <p>Cancellation requested</p>}
        {data.partially_failed && (
          <p className="failure">Partially failed. Earlier writes are still in effect.</p>
        )}
        {data.failure_code && <p className="failure">{label(data.failure_code)}</p>}
        {data.next_attempt_at && <p>Next attempt at {timestamp(data.next_attempt_at)}</p>}
      </div>
      <ol className="steps">
        {data.steps.map((step) => {
          const Icon =
            step.status === "succeeded"
              ? Check
              : step.status === "failed"
                ? X
                : step.status === "skipped"
                  ? Minus
                  : Clock3;
          return (
            <li key={step.step_id}>
              <span className={`node ${step.status}`}>
                <Icon size={16} />
              </span>
              <div className="line">
                <strong>{label(step.step_id)}</strong>
                <Status value={step.status} />
              </div>
              {data.replay_of && step.status === "succeeded" && !step.attempts.length && (
                <p>Verified result carried forward from the original execution.</p>
              )}
              {!step.attempts.length && step.error_code && <p>{label(step.error_code)}</p>}
              {step.attempts.map((attempt) => (
                <div className="attempt" key={attempt.number}>
                  <div className="line">
                    <strong>
                      Attempt {attempt.number} · {label(attempt.kind)}
                    </strong>
                    <Status value={attempt.status} />
                  </div>
                  <p>
                    {attempt.http_status !== null && <b>HTTP {attempt.http_status} · </b>}
                    {timestamp(attempt.started_at)}
                    {attempt.finished_at &&
                      " · " +
                        (Date.parse(attempt.finished_at) - Date.parse(attempt.started_at)) +
                        " ms"}
                  </p>
                  {attempt.error_code && <p className="failure">{label(attempt.error_code)}</p>}
                  {attempt.external_reference && (
                    <>
                      <small>External reference</small>
                      <code>{attempt.external_reference}</code>
                    </>
                  )}
                  <small>Trace ID</small>
                  <code>{attempt.trace_id}</code>
                </div>
              ))}
            </li>
          );
        })}
      </ol>
      {!data.steps.length && (
        <p className="waiting">
          {active(data.status) ? "Waiting for the worker to start…" : "No steps recorded."}
        </p>
      )}
      <dl className="identifiers">
        <dt>Execution ID</dt>
        <dd>
          <code>{data.id}</code>
        </dd>
        {data.replay_of && (
          <>
            <dt>Replay of</dt>
            <dd>
              <code>{data.replay_of}</code>
            </dd>
          </>
        )}
        <dt>Correlation ID</dt>
        <dd>
          <code>{data.correlation_id}</code>
        </dd>
        <dt>Workflow ID</dt>
        <dd>
          <code>{data.workflow_id}</code>
        </dd>
      </dl>
    </>
  );
}
