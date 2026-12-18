export type Membership = {
  organization: { id: string; name: string };
  role: string;
  permissions: string[];
};
export type Member = {
  user_id: string;
  display_name: string;
  role: string;
  active: boolean;
  revision: number;
};
export type DeadLetter = {
  id: string;
  execution_id: string;
  generation: number;
  reason: string;
  deliveries: number;
  recorded_at: string;
  redriven_at: string | null;
  can_redrive: boolean;
};
export type Profile = { id: string; display_name: string; memberships: Membership[] };
export type Workflow = {
  id: string;
  name: string;
  version: number;
  payment_only: boolean;
  trigger: "manual" | "webhook" | "schedule" | "gateway";
};
export type Run = {
  generation: number;
  id: string;
  workflow_id: string;
  workflow_version: number;
  cancel_requested: boolean;
  replay_of: string | null;
  status: string;
  created_at: string;
  retry_count: number;
  next_attempt_at: string | null;
  failure_code: string | null;
};
type Attempt = {
  number: number;
  kind: "read" | "batch" | "write" | "verify" | "reuse";
  status: string;
  trace_id: string;
  external_reference: string | null;
  http_status: number | null;
  error_code: string | null;
  started_at: string;
  finished_at: string | null;
};
export type Timeline = Run & {
  partially_failed: boolean;
  trigger: string;
  correlation_id: string;
  steps: { step_id: string; status: string; error_code: string | null; attempts: Attempt[] }[];
};
export type Payment = { payment_id: string; total_minor: number; currency: string };

export type Incident = {
  id: string;
  workflow_id: string;
  workflow_version: number;
  step_id: string | null;
  connector: string | null;
  status: "open" | "acknowledged" | "resolved";
  severity: string;
  category: string;
  code: string;
  occurrence_count: number;
  revision: number;
  last_seen_at: string;
  last_alert_at: string | null;
};
export type Occurrence = {
  number: number;
  seen_at: string;
  execution_id: string | null;
  generation: number | null;
  run_id: string | null;
  finding_number: number | null;
  alert: { threshold: number; window_seconds: number } | null;
};
type IncidentDetail = Incident & { occurrences: Occurrence[]; next_before: number | null };
type Metrics = {
  accepted: number;
  failed: number;
  succeeded: number;
  outcome_unknown: number;
  execution_latency: { p95_ms: number | null };
  queue_lag_seconds: number;
  expired_leases: number;
  unresolved_incidents: number;
  queue_depth: number;
  alerts: number;
  discrepancies: number;
  success_rate: number | null;
};
export type Proposal = {
  id: string;
  incident_revision: number;
  revision: number;
  kind: "repair" | "correction";
  target_version: number;
  plan: {
    citation: { diagnosis_id: string; category: string; evidence_ids: string[] } | null;
    base_version: number;
    carried: string[];
    start_step: string;
    writes: {
      step_id: string;
      action: string;
      connection_id: string;
      connection_revision: number;
    }[];
  };
  requested_by: string;
  approved_by: string | null;
  applied_by: string | null;
  execution_id: string | null;
};
export type IncidentAction = "acknowledge" | "resolve";

export class ApiError extends Error {
  constructor(public status: number) {
    super("Request failed");
  }
}

export function client(token: string, tenant?: string) {
  async function fetchResponse(path: string, init: RequestInit): Promise<Response> {
    const headers = new Headers(init.headers);
    headers.set("Authorization", `Bearer ${token}`);
    if (tenant) headers.set("X-Organization-ID", tenant);
    const timeout = AbortSignal.timeout(15000);
    const response = await fetch(`/api/v1/${path}`, {
      ...init,
      headers,
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      signal: init.signal ? AbortSignal.any([init.signal, timeout]) : timeout,
    });
    if (!response.ok) throw new ApiError(response.status);
    return response;
  }
  async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
    return (await fetchResponse(path, init)).json();
  }
  return {
    tenant,
    revokeDocument: async (id: string, version: number) => {
      await fetchResponse(`documents/${id}?expected_version=${version}`, { method: "DELETE" });
    },
    get: <T>(path: string, signal: AbortSignal) => request<T>(path, { signal }),
    send: <T>(path: string, body?: unknown, method = "POST", extra: Record<string, string> = {}) =>
      request<T>(path, {
        method,
        headers: { "Content-Type": "application/json", ...extra },
        body: body === undefined ? undefined : JSON.stringify(body),
      }),
    members: (after: string, signal: AbortSignal) =>
      request<Member[]>(`members?limit=11${after ? `&after=${after}` : ""}`, { signal }),
    changeMember: (id: string, role: string, revision: number) =>
      request<Member>(`members/${encodeURIComponent(id)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: role || null, expected_revision: revision }),
      }),
    letters: (after: string, signal: AbortSignal) =>
      request<DeadLetter[]>(`dead-letters?limit=11${after ? `&after=${after}` : ""}`, { signal }),
    redrive: (letter: DeadLetter) =>
      request<DeadLetter>(`dead-letters/${letter.id}/redrive`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_generation: letter.generation }),
      }),
    proposals: (id: string, number: number, signal: AbortSignal) =>
      request<Proposal[]>(`proposals?incident_id=${id}&occurrence=${number}`, { signal }),
    propose: (
      incident: Incident,
      number: number,
      fixtures: unknown,
      diagnosisId?: string,
      replaces?: string,
    ) =>
      request<Proposal>("proposals", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          incident_id: incident.id,
          occurrence: number,
          expected_revision: incident.revision,
          fixtures,
          diagnosis_id: diagnosisId,
          replaces,
        }),
      }),
    reviewProposal: (proposal: Proposal, action: "approve" | "apply") =>
      request<Proposal>(`proposals/${proposal.id}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_revision: proposal.revision }),
      }),
    metrics: (signal: AbortSignal) => request<Metrics>("metrics/summary", { signal }),
    incidents: (status: string, after: string, signal: AbortSignal) => {
      const params = new URLSearchParams({ limit: "9" });
      if (after) params.set("after", after);
      if (status === "alerted") params.set("alerted", "true");
      else if (status) params.set("status", status);
      return request<Incident[]>(`incidents?${params}`, { signal });
    },
    incident: (id: string, before: number, signal: AbortSignal) =>
      request<IncidentDetail>(`incidents/${id}?limit=5${before ? `&before=${before}` : ""}`, {
        signal,
      }),
    finding: (id: string, number: number, signal: AbortSignal) =>
      request<{
        findings: {
          number: number;
          kind: string;
          record_key: string;
          evidence: Record<string, unknown>;
        }[];
      }>(`reconciliation/runs/${id}?limit=1&after=${number - 1}`, { signal }),
    triage: (row: Incident, action: IncidentAction) =>
      request<Incident>(`incidents/${row.id}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_revision: row.revision }),
      }),
    profile: () => request<Profile>("me"),
    async catalog(signal: AbortSignal) {
      const rows: Workflow[] = [];
      let after = "";
      while (true) {
        const page = await request<Workflow[]>(`workflows/published?limit=100${after}`, { signal });
        rows.push(...page);
        if (page.length < 100) return rows.sort((a, b) => a.name.localeCompare(b.name));
        after = `&after=${page[page.length - 1].id}`;
      }
    },
    history(filters: Record<string, string>, signal: AbortSignal) {
      const params = new URLSearchParams();
      for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
      return request<Run[]>(`executions?${params}`, { signal });
    },
    timeline: (id: string, signal: AbortSignal) =>
      request<Timeline>(`executions/${id}`, { signal }),
    submit(workflow: Workflow, event: Payment | string, key: string) {
      return request<{ execution_id: string }>(`workflows/${workflow.id}/executions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": key,
          "Expected-Version": String(workflow.version),
        },
        body: typeof event === "string" ? event : JSON.stringify(event),
      });
    },
  };
}
export type Api = ReturnType<typeof client>;
