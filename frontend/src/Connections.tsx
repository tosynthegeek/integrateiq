import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { type Api, ApiError } from "./api";
import { type Props, useList } from "./lists";

const targets = { sftp: "shipments", postgresql: "accounting", sqlserver: "reporting" };
type Protocol = "rest" | "soap" | keyof typeof targets;
type Connection = {
  id: string;
  revision: number;
  enabled: boolean;
  protocol: Protocol;
  name: string;
  base_url?: string;
  auth_type?: string;
  secret_ref?: string;
  timeout_seconds: number;
};

function Editor({
  api,
  row,
  done,
}: {
  api: Api;
  row?: Connection;
  done: (row: Connection) => void;
}) {
  const [protocol, setProtocol] = useState<Protocol>(row?.protocol ?? "rest");
  const [auth, setAuth] = useState(row?.auth_type ?? "none");
  const http = protocol === "rest" || protocol === "soap";
  const save = useMutation({
    mutationFn: (changes: object) =>
      row
        ? api.send<Connection>(
            `connections/${row.id}`,
            { ...changes, expected_revision: row.revision },
            "PATCH",
          )
        : api.send<Connection>("connections", {
            protocol,
            ...changes,
            ...(!http ? { target: targets[protocol] } : {}),
          }),
    onSuccess: done,
  });
  const test = useMutation({
    mutationFn: (current: Connection) =>
      api.send<{ healthy: boolean; reason: string }>(
        `connections/${current.id}/test?revision=${current.revision}`,
      ),
  });
  return (
    <form
      className="card summary stack"
      onSubmit={(e) => {
        e.preventDefault();
        const form = new FormData(e.currentTarget);
        if (!window.confirm(row ? "Save a revised connection?" : "Create this connection?")) return;
        save.mutate({
          name: form.get("name"),
          timeout_seconds: Number(form.get("timeout")),
          secret_ref: form.get("ref"),
          ...(http ? { base_url: form.get("url"), auth_type: auth } : {}),
        });
      }}
    >
      <h2>{row ? "Edit connection" : "New connection"}</h2>
      {row && (
        <div>
          <code>{row.id}</code>
          <small>
            Revision {row.revision} · {row.enabled ? "Enabled" : "Disabled"}
          </small>
        </div>
      )}
      <label>
        Connection name
        <input name="name" required maxLength={120} defaultValue={row?.name} />
      </label>
      <label>
        Protocol
        <select
          disabled={!!row}
          value={protocol}
          onChange={(e) => setProtocol(e.target.value as Protocol)}
        >
          {Object.entries({
            rest: "REST",
            soap: "SOAP",
            postgresql: "PostgreSQL",
            sftp: "SFTP",
            sqlserver: "SQL Server",
          }).map(([key, value]) => (
            <option key={key} value={key}>
              {value}
            </option>
          ))}
        </select>
      </label>
      {http ? (
        <>
          <label>
            Base URL
            <input type="url" name="url" required defaultValue={row?.base_url} />
          </label>
          <label>
            Authentication
            <select value={auth} onChange={(e) => setAuth(e.target.value)}>
              <option value="none">None</option>
              <option value="bearer">Bearer</option>
              <option value="api_key">API key</option>
            </select>
          </label>
        </>
      ) : (
        <p>Target · {targets[protocol]}</p>
      )}
      {(!http || auth !== "none") && (
        <label>
          Secret reference
          <input
            key={protocol}
            name="ref"
            required
            pattern="[a-zA-Z][a-zA-Z0-9_\-]{0,63}"
            readOnly={protocol === "sftp"}
            defaultValue={protocol === "sftp" ? "logistics" : row?.secret_ref}
          />
          <small>Use the registered alias. Never enter a password or token.</small>
        </label>
      )}
      <label>
        Timeout in seconds
        <input
          type="number"
          name="timeout"
          min={1}
          max={10}
          required
          defaultValue={row?.timeout_seconds ?? 5}
        />
      </label>
      <div className="actions">
        <button type="submit" className="primary" disabled={save.isPending}>
          {row ? "Save changes" : "Create connection"}
        </button>
        {row && (
          <>
            <button
              type="button"
              disabled={test.isPending || !row.enabled || save.isPending}
              onClick={() => test.mutate(row)}
            >
              Test saved connection
            </button>
            <button
              type="button"
              disabled={save.isPending}
              onClick={() => {
                if (
                  window.confirm(
                    `${row.enabled ? "Disable" : "Enable"} ${row.name} across all versions?`,
                  )
                )
                  save.mutate({ enabled: !row.enabled });
              }}
            >
              {row.enabled ? "Disable" : "Enable"}
            </button>
          </>
        )}
      </div>
      {save.isError && (
        <p role="alert">
          {save.error instanceof ApiError && save.error.status === 409
            ? "Revision changed. Refresh and reselect the connection."
            : "Save failed. Check the endpoint, timeout and credential reference."}
        </p>
      )}
      {test.isError && <p role="alert">Check failed. Refresh the connection.</p>}
      {test.data && (
        <p role="status">{test.data.healthy ? "Healthy" : `Unavailable · ${test.data.reason}`}</p>
      )}
    </form>
  );
}

export function Connections(props: Props) {
  const list = useList<Connection>(props, "connections");
  const [row, select] = useState<Connection>();
  const [notice, setNotice] = useState("");
  return (
    <main className="shell manage">
      <div className="page-title">
        <h1>Connections</h1>
        <p>Use the connection ID and revision in workflow steps.</p>
      </div>
      <div className="workspace">
        <section className="card">
          <div className="heading line">
            <h2>Registered systems</h2>
            <button
              type="button"
              onClick={() => {
                select(undefined);
                setNotice("");
              }}
            >
              New
            </button>
            <button type="button" onClick={() => list.refresh()}>
              Refresh
            </button>
          </div>
          {list.rows.map((item) => (
            <button
              type="button"
              className="run"
              key={item.id}
              aria-pressed={row?.id === item.id}
              onClick={() => {
                select(item);
                setNotice("");
              }}
            >
              <strong>{item.name}</strong>
              <small>
                {item.protocol.toUpperCase()} · r{item.revision} ·{" "}
                {item.enabled ? "Enabled" : "Disabled"}
              </small>
            </button>
          ))}
          {list.footer}
        </section>
        <div>
          {notice && (
            <p role="status" className="notice">
              {notice}
            </p>
          )}
          <Editor
            key={row ? row.id + row.revision : "new"}
            row={row}
            api={props.api}
            done={(next) => {
              select(next);
              list.refresh();
              setNotice(`Saved ${next.name} · revision ${next.revision}`);
            }}
          />
        </div>
      </div>
    </main>
  );
}
