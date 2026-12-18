export type Membership = {
  organization: { id: string; name: string };
  role: string;
  permissions: string[];
};
export type Profile = { display_name: string; memberships: Membership[] };
export type Workflow = {
  id: string;
  name: string;
  version: number;
  payment_only: boolean;
  trigger: "manual" | "webhook" | "schedule";
};
export type Run = {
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

export class ApiError extends Error {
  constructor(public status: number) {
    super("Request failed");
  }
}

export function client(token: string, tenant?: string) {
  async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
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
    return response.json();
  }
  return {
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
    submit(workflow: Workflow, payment: Payment, key: string) {
      return request<{ execution_id: string }>(`workflows/${workflow.id}/executions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": key,
          "Expected-Version": String(workflow.version),
        },
        body: JSON.stringify(payment),
      });
    },
  };
}
export type Api = ReturnType<typeof client>;
