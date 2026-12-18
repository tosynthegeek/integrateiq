import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { Api, Incident, Membership } from "./api";
import { useDiagnosis } from "./Diagnostics";
import { label } from "./format";
import { TimelinePanel } from "./Timeline";

type Props = { api: Api; incident: Incident; occurrence: number; membership: Membership };
export function RecoveryPanel({ api, incident, occurrence, membership }: Props) {
  const org = membership.organization.id;
  const allowed = (permission: string) => membership.permissions.includes(permission);
  const cache = useQueryClient();
  const [fixtures, setFixtures] = useState("");
  const report = useDiagnosis(api, incident, allowed("incidents:diagnose"));
  const [cite, setCite] = useState("");
  const available =
    !report.isError && report.data?.status === "complete" && report.data.occurrence === occurrence
      ? report.data.id
      : null;
  const history = useQuery({
    queryKey: ["incidents", org, "proposals", incident.id, occurrence],
    queryFn: ({ signal }) => api.proposals(incident.id, occurrence, signal),
    refetchInterval: 15000,
  });
  const proposal = history.data?.[0];
  const result = proposal?.execution_id;
  const execution = useQuery({
    queryKey: ["timeline", org, result],
    enabled: !!result,
    queryFn: ({ signal }) => api.timeline(result ?? "", signal),
    refetchInterval: (q) =>
      ["pending", "running", "retry_wait"].includes(q.state.data?.status ?? "") ? 2500 : false,
  });
  const submit = useMutation({
    mutationFn: async (action: "propose" | "approve" | "apply") => {
      if (action === "propose")
        return api.propose(
          incident,
          occurrence,
          JSON.parse(fixtures.trim() || "{}"),
          cite || undefined,
          proposal?.id,
        );
      if (!proposal) throw new Error("Missing proposal");
      return api.reviewProposal(proposal, action);
    },
    onSettled: () => cache.invalidateQueries({ queryKey: ["incidents", org] }),
  });
  if (history.isError) return <p role="alert">Recovery history unavailable.</p>;
  if (!history.data) return <p>Checking recovery history…</p>;
  const repair = incident.category === "reconciliation";
  const eligible =
    incident.status !== "resolved" &&
    (incident.category === "failure" ||
      (repair &&
        (incident.code === "missing" ||
          (incident.connector === "sqlserver" && ["late", "mismatch"].includes(incident.code)))));
  const current = proposal?.incident_revision === incident.revision;
  const action = proposal?.revision === 1 ? "approve" : "apply";
  return (
    <div className="summary recovery">
      <h3>{repair ? "Record repair" : "Corrected version"}</h3>
      {proposal && (
        <>
          <p>
            v{proposal.plan.base_version} → v{proposal.target_version} ·{" "}
            {result
              ? execution.data
                ? label(execution.data.status)
                : "Queued"
              : !current
                ? "Out of date"
                : proposal.approved_by
                  ? "Approved"
                  : "Awaiting approval"}
          </p>
          <small>Requested by {proposal.requested_by}</small>
          <small>
            Proposal {proposal.id} · revision {proposal.revision}
          </small>
          {proposal.plan.citation && (
            <details>
              <summary>Diagnosis · {label(proposal.plan.citation.category)}</summary>
              <small>{proposal.plan.citation.diagnosis_id}</small>
              {proposal.plan.citation.evidence_ids.map((id) => (
                <small key={id}>{id}</small>
              ))}
            </details>
          )}
          <p>Carry forward · {proposal.plan.carried.map(label).join(", ") || "No steps"}</p>
          <p>Start at · {label(proposal.plan.start_step)}</p>
          {proposal.plan.writes.map((write) => (
            <div key={write.step_id}>
              <strong>{label(write.action)}</strong>
              <small>
                Connection {write.connection_id} · revision {write.connection_revision}
              </small>
            </div>
          ))}
          {proposal.approved_by && <small>Approved by {proposal.approved_by}</small>}
          {result && (
            <>
              <small>Execution {result}</small>
              {execution.isError ? (
                <p role="alert">Execution unavailable.</p>
              ) : (
                execution.data && (
                  <TimelinePanel data={execution.data} name={label(execution.data.status)} />
                )
              )}
            </>
          )}
          {eligible &&
            current &&
            !result &&
            allowed(action === "approve" ? "changes:approve" : "changes:apply") && (
              <button
                disabled={submit.isPending}
                type="button"
                onClick={() => {
                  if (
                    window.confirm(
                      action === "approve"
                        ? "Approve this exact plan?"
                        : "Queue this approved execution and its listed writes?",
                    )
                  )
                    submit.mutate(action);
                }}
              >
                {action === "approve" ? "Approve plan" : "Apply and queue"}
              </button>
            )}
        </>
      )}
      {eligible && !result && allowed("recovery:request") && (
        <>
          <p>
            {repair
              ? "Check this finding for a single-record repair. The worker verifies the destination before writing."
              : "Publish the correction first. Preview uses the latest version and the original event."}
          </p>
          {(available || cite) && (
            <label>
              <input
                type="checkbox"
                checked={!!cite}
                onChange={(e) => setCite(e.target.checked ? (available ?? "") : "")}
              />
              {cite && available !== cite
                ? "Diagnosis changed. Clear selection and review again."
                : "Attach the current diagnosis and its sources"}
            </label>
          )}
          {!repair && (
            <details>
              <summary>Read fixtures for remaining steps</summary>
              <textarea
                aria-label="Read fixtures as JSON"
                value={fixtures}
                onChange={(e) => setFixtures(e.target.value)}
                placeholder="{}"
              />
            </details>
          )}
          <button
            type="button"
            disabled={submit.isPending || (!!cite && available !== cite)}
            onClick={() => {
              if (
                !proposal ||
                window.confirm("Replace this plan? Any existing approval will no longer apply.")
              )
                submit.mutate("propose");
            }}
          >
            {proposal ? "Replace plan and request" : "Preview and request"}{" "}
            {repair ? "repair" : "correction"}
          </button>
        </>
      )}
      {!eligible && !result && <p>No automatic recovery is available for this occurrence.</p>}
      {submit.error && (
        <p role="alert">
          {submit.error instanceof SyntaxError
            ? "Enter valid fixture JSON."
            : "Recovery unavailable. Check for a current proposal, compatible version and fresh evidence."}
        </p>
      )}
    </div>
  );
}
