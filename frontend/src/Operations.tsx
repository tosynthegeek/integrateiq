import { useMutation, useQuery } from "@tanstack/react-query";
import { Inbox, Users } from "lucide-react";
import { useState } from "react";
import type { Api, Member, Membership } from "./api";
import { label, timestamp } from "./format";

type Props = { api: Api; membership: Membership; viewer: string; logout: () => void };

function usePages() {
  const [pages, setPages] = useState<string[]>([]);
  return {
    after: pages.at(-1) ?? "",
    links: (next?: string) => (
      <div className="line pagination">
        <button type="button" disabled={!pages.length} onClick={() => setPages(pages.slice(0, -1))}>
          Previous
        </button>
        <small>Page {pages.length + 1}</small>
        <button type="button" disabled={!next} onClick={() => next && setPages([...pages, next])}>
          Next
        </button>
      </div>
    ),
  };
}

function DeadLetters({ api, membership }: Props) {
  const page = usePages();
  const org = membership.organization.id;
  const rows = useQuery({
    queryKey: ["dead-letters", org, page.after],
    queryFn: ({ signal }) => api.letters(page.after, signal),
    refetchInterval: 15000,
  });
  const send = useMutation({ mutationFn: api.redrive, onSettled: () => rows.refetch() });
  const canRedrive = membership.permissions.includes("recovery:execute");
  return (
    <section className="card" aria-label="Dead letters">
      <div className="heading line">
        <h2>
          <Inbox size={18} />
          Dead letters
        </h2>
        <button type="button" onClick={() => rows.refetch()}>
          Refresh
        </button>
      </div>
      {rows.isPending ? (
        <p className="empty">Loading…</p>
      ) : rows.isError ? (
        <p role="alert">Queue history unavailable.</p>
      ) : !rows.data.length ? (
        <p className="empty">No dead letters</p>
      ) : (
        rows.data.slice(0, 10).map((item) => (
          <div className="summary" key={item.id}>
            <strong>{label(item.reason)}</strong>
            <small>
              {timestamp(item.recorded_at)} · {item.deliveries} deliveries · generation{" "}
              {item.generation}
            </small>
            <small>Execution</small>
            <code>{item.execution_id}</code>
            {item.redriven_at ? (
              <p>Redriven · {timestamp(item.redriven_at)}</p>
            ) : item.can_redrive && canRedrive ? (
              <button
                type="button"
                disabled={send.isPending}
                onClick={() => {
                  if (
                    window.confirm(
                      "Redrive this dispatch using its original execution and remaining retry budget?",
                    )
                  )
                    send.mutate(item);
                }}
              >
                Redrive
              </button>
            ) : (
              <p>Inspection only</p>
            )}
          </div>
        ))
      )}
      {send.isError && (
        <p role="alert">Could not redrive this dispatch. Check the latest execution status.</p>
      )}
      {page.links(rows.data?.[10] ? rows.data[9].id : undefined)}
    </section>
  );
}

function MemberForm({
  member,
  save,
  pending,
}: {
  member?: Member;
  save: (id: string, role: string) => void;
  pending: boolean;
}) {
  const [role, setRole] = useState(member?.active ? member.role : "viewer");
  const [id, setID] = useState(member?.user_id ?? "");
  return (
    <form
      className="summary"
      onSubmit={(e) => {
        e.preventDefault();
        if (
          window.confirm(
            `Set ${member?.display_name ?? id} to ${role || "no access"} in this organization?`,
          )
        )
          save(id.trim(), role);
      }}
    >
      {member ? (
        <>
          <strong>
            {member.display_name} · {member.active ? label(member.role) : "Revoked"}
          </strong>
          <small>{member.user_id}</small>
        </>
      ) : (
        <label>
          Existing user ID
          <input
            value={id}
            required
            pattern="[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
            onChange={(e) => setID(e.target.value)}
          />
        </label>
      )}
      <div className="actions">
        <select
          aria-label={`Role for ${member?.display_name ?? "new member"}`}
          value={role}
          onChange={(e) => setRole(e.target.value)}
        >
          {["viewer", "operator", "admin"].map((value) => (
            <option key={value} value={value}>
              {label(value)}
            </option>
          ))}
          {member?.active && <option value="">Revoke access</option>}
        </select>
        <button type="submit" disabled={pending || (member?.active && role === member.role)}>
          {member ? (member.active ? "Save" : "Restore") : "Add"}
        </button>
      </div>
    </form>
  );
}

function Members({ api, membership, viewer, logout }: Props) {
  const page = usePages();
  const org = membership.organization.id;
  const rows = useQuery({
    queryKey: ["members", org, page.after],
    queryFn: ({ signal }) => api.members(page.after, signal),
  });
  const update = useMutation({
    mutationFn: ({ id, role, revision }: { id: string; role: string; revision: number }) =>
      api.changeMember(id, role, revision),
    onSuccess: (row) => {
      if (row.user_id === viewer) logout();
    },
    onSettled: () => rows.refetch(),
  });
  return (
    <section className="card" aria-label="Members">
      <div className="heading line">
        <h2>
          <Users size={18} />
          Members
        </h2>
        <button type="button" onClick={() => rows.refetch()}>
          Refresh
        </button>
      </div>
      {update.isError && (
        <p role="alert">Change rejected. Check the user ID, current permissions and last admin.</p>
      )}
      {update.isSuccess && (
        <p className="notice" role="status">
          Updated access for {update.data.display_name}.
        </p>
      )}
      {rows.isPending ? (
        <p className="empty">Loading…</p>
      ) : rows.isError ? (
        <p role="alert">Memberships unavailable.</p>
      ) : (
        <>
          <MemberForm
            key={`${update.data?.revision}-${update.data?.user_id}`}
            pending={update.isPending}
            save={(id, role) => update.mutate({ id, role, revision: 0 })}
          />
          {rows.data.slice(0, 10).map((row) => (
            <MemberForm
              key={row.user_id + row.revision}
              member={row}
              pending={update.isPending}
              save={(id, role) => update.mutate({ id, role, revision: row.revision })}
            />
          ))}
          {page.links(rows.data[10] ? rows.data[9].user_id : undefined)}
        </>
      )}
    </section>
  );
}

export function Operations(props: Props) {
  const admin = props.membership.permissions.includes("members:manage");
  return (
    <main className="shell operations">
      <div className="page-title">
        <h1>Operations</h1>
        <p>Inspect delivery failures{admin ? " and manage organization access" : ""}.</p>
      </div>
      <div className="workspace">
        <DeadLetters {...props} />
        {admin && <Members {...props} />}
      </div>
    </main>
  );
}
