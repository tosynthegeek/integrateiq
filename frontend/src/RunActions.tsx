import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import type { Api, Membership, Run, Timeline } from "./api";
import { active, label } from "./format";

type Review = {
  mode: "resume" | "replay";
  target_version: number;
  expected_generation: number;
  start_step: string;
  writes: { step_id: string; action: string; connection_id: string; connection_revision: number }[];
};
type Props = { data: Timeline; api: Api; membership: Membership; accepted: (id: string) => void };

export function RunActions({ data, api, membership, accepted }: Props) {
  const path = `executions/${data.id}`;
  const [target, setTarget] = useState(String(data.workflow_version));
  const can = (permission: string) => membership.permissions.includes(permission);
  const preview = useMutation({
    mutationFn: async (mode: Review["mode"]) => {
      const params = new URLSearchParams({
        mode,
        target_version: mode === "resume" ? String(data.workflow_version) : target,
      });
      const plan = await api.get<Review>(
        `${path}/replay-preview?${params}`,
        AbortSignal.timeout(15000),
      );
      return { ...plan, request_id: mode === "replay" ? crypto.randomUUID() : undefined };
    },
  });
  const perform = useMutation({
    mutationFn: (action: "cancel" | "recover") => {
      const plan = preview.data;
      if (action === "cancel") return api.send<Run>(`${path}/cancel`);
      if (!plan) throw new Error();
      const { mode, target_version, expected_generation, request_id, writes } = plan;
      return api.send<Run>(`${path}/replay`, {
        mode,
        target_version,
        expected_generation,
        request_id,
        approved_writes: writes.map((w) => w.step_id),
      });
    },
    onSuccess: (row) => accepted(row.id),
  });
  if (data.trigger === "gateway" || data.trigger === "repair" || data.status === "outcome_unknown")
    return null;
  const plan = preview.data;
  if (active(data.status) && (!can("executions:cancel") || data.cancel_requested)) return null;
  if (!active(data.status) && !can("recovery:request")) return null;
  return (
    <div className="summary stack">
      {active(data.status) ? (
        <button
          disabled={perform.isPending}
          type="button"
          onClick={() => {
            if (window.confirm("Request cancellation? Completed writes remain in effect."))
              perform.mutate("cancel");
          }}
        >
          Cancel execution
        </button>
      ) : (
        <>
          <h2>Recovery</h2>
          <fieldset className="stack" disabled={preview.isPending || perform.isPending}>
            <div className="actions">
              {data.status === "failed" && (
                <button type="button" onClick={() => preview.mutate("resume")}>
                  Preview resume
                </button>
              )}
              <label>
                Replay version
                <input
                  type="number"
                  min={data.workflow_version}
                  max={2147483647}
                  disabled={data.status === "failed"}
                  value={target}
                  onChange={(e) => {
                    setTarget(e.target.value);
                    preview.reset();
                  }}
                />
              </label>
              <button type="button" onClick={() => preview.mutate("replay")}>
                Preview replay
              </button>
            </div>
            {preview.isError && (
              <p role="alert">
                Recovery unavailable. Check version, attempt budget and connection status.
              </p>
            )}
            {plan && (
              <>
                <strong>
                  {label(plan.mode)} v{plan.target_version} from {plan.start_step} · generation{" "}
                  {plan.expected_generation}
                </strong>
                {!plan.writes.length ? (
                  <p>No external writes in this plan.</p>
                ) : (
                  plan.writes.map((w) => (
                    <p key={w.step_id}>
                      {w.step_id} · {w.action}
                      <small>
                        Connection {w.connection_id} · r{w.connection_revision}
                      </small>
                    </p>
                  ))
                )}
                {can("recovery:execute") ? (
                  <button
                    type="button"
                    onClick={() => {
                      if (window.confirm(`Authorize ${plan.mode} and all listed writes?`))
                        perform.mutate("recover");
                    }}
                  >
                    Authorize {plan.mode}
                  </button>
                ) : (
                  <p>An admin must authorize this plan.</p>
                )}
              </>
            )}
          </fieldset>
        </>
      )}
      {perform.isError && (
        <p role="alert">Action unconfirmed. Refresh the timeline before trying again.</p>
      )}
    </div>
  );
}
