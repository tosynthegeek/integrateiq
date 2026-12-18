import "@fontsource-variable/inter";
import "./style.css";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ArrowRight, Building2, GitFork, KeyRound, LogOut } from "lucide-react";
import { type FormEvent, StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { Assistant } from "./Assistant";
import { ApiError, client } from "./api";
import { initialize, type Login, type Session, signIn } from "./auth";
import { Connections } from "./Connections";
import { Dashboard } from "./Dashboard";
import { Documents } from "./Diagnostics";
import { label } from "./format";
import { Incidents } from "./Incidents";
import { Overview, Settings } from "./Management";
import { Operations } from "./Operations";
import { Reconciliation } from "./Reconciliation";
import { Workflows } from "./Workflows";

function Brand() {
  return (
    <div className="brand">
      <span>
        <GitFork size={22} />
      </span>
      IntegrateIQ
    </div>
  );
}

function SignIn({ login, onLogin }: { login: Login; onLogin: (session: Session) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(login.error ?? "");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = String(new FormData(event.currentTarget).get("token")).trim();
    setBusy(true);
    setError("");
    try {
      if (login.redirect) return await login.redirect();
      if (login.local) onLogin(await signIn(token));
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 401
          ? "Check your token and make sure local authentication is enabled."
          : e instanceof Error && e.message === "No membership"
            ? "You have no active organization memberships."
            : "Could not connect. Check that the API is running.",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="entry">
      <form className="login card" onSubmit={submit}>
        <Brand />
        <h1>Execution console</h1>
        <p>Sign in to manage integrations and inspect workflow activity.</p>
        {login.local && (
          <label>
            Local access token
            <input
              type="password"
              name="token"
              autoComplete="off"
              required
              placeholder="Enter your token"
            />
          </label>
        )}
        {error && <p role="alert">{error}</p>}
        {(login.local || login.redirect) && (
          <button className="primary" disabled={busy} type="submit">
            {busy ? "Connecting…" : login.redirect ? "Sign in with Microsoft" : "Sign in"}{" "}
            <ArrowRight size={17} />
          </button>
        )}
        <small>
          <KeyRound size={14} /> Your token stays in this tab until you reload or sign out.
        </small>
      </form>
    </main>
  );
}

function Console({ session, logout }: { session: Session; logout: () => void }) {
  const { profile, token } = session;
  const [memberships, setMemberships] = useState(profile.memberships);
  const [current, setCurrent] = useState(memberships[0].organization.id);
  const membership = memberships.find((m) => m.organization.id === current) ?? memberships[0];
  const [execution, show] = useState("");
  const org = membership.organization.id;
  const [tab, setTab] = useState("Executions");
  const api = client(token, org);
  const props = { api, membership };
  const tabs = ["Overview", "Executions", "Incidents", "Reconciliation", "Operations"];
  if (membership.permissions.includes("workflows:run")) tabs.splice(1, 0, "Workflows");
  if (membership.permissions.includes("incidents:diagnose")) tabs.push("Documents", "Assistant");
  if (membership.permissions.includes("connections:manage")) tabs.push("Connections");
  if (membership.permissions.includes("organization:manage")) tabs.push("Settings");
  const visible = tabs.includes(tab) ? tab : "Executions";
  // Keep the cache local to this login. Tenant changes reset UI and query state.
  const [cache] = useState(
    () => new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } }),
  );
  return (
    <QueryClientProvider client={cache}>
      <header>
        <div className="shell bar">
          <Brand />
          <div className="org">
            <Building2 size={16} />
            <select
              aria-label="Organization"
              value={org}
              onChange={(e) => {
                setCurrent(e.target.value);
                show("");
              }}
            >
              {memberships.map(({ organization: o }) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
          </div>
          <div className="person">
            <b>{profile.display_name[0]}</b>
            <span>
              {profile.display_name}
              <small>{label(membership.role)}</small>
            </span>
          </div>
          <button
            className="icon"
            type="button"
            aria-label="Sign out"
            title="Sign out"
            onClick={logout}
          >
            <LogOut size={18} />
          </button>
        </div>
      </header>
      <nav className="shell actions tabs" aria-label="Operations">
        {tabs.map((name) => (
          <button
            type="button"
            key={name}
            aria-pressed={visible === name}
            onClick={() => {
              show("");
              setTab(name);
            }}
          >
            {name}
          </button>
        ))}
      </nav>
      {visible === "Assistant" ? (
        <Assistant
          {...props}
          key={org}
          openExecution={(id) => {
            show(id);
            setTab("Executions");
          }}
        />
      ) : visible === "Documents" ? (
        <Documents {...props} key={org} />
      ) : visible === "Overview" ? (
        <Overview {...props} key={org} />
      ) : visible === "Connections" ? (
        <Connections key={org} {...props} />
      ) : visible === "Settings" ? (
        <Settings
          key={org}
          {...props}
          rename={(name) =>
            setMemberships((rows) =>
              rows.map((row) =>
                row.organization.id === org ? { ...row, organization: { id: org, name } } : row,
              ),
            )
          }
        />
      ) : visible === "Workflows" ? (
        <Workflows
          {...props}
          key={org}
          accepted={(id) => {
            show(id);
            setTab("Executions");
          }}
        />
      ) : visible === "Reconciliation" ? (
        <Reconciliation key={org} {...props} />
      ) : visible === "Operations" ? (
        <Operations
          key={org}
          api={api}
          membership={membership}
          viewer={profile.id}
          logout={logout}
        />
      ) : visible === "Incidents" ? (
        <Incidents key={org} api={api} membership={membership} />
      ) : (
        <Dashboard initial={execution} key={org + execution} api={api} membership={membership} />
      )}
    </QueryClientProvider>
  );
}

function App({ login }: { login: Login }) {
  const [session, setSession] = useState<Session | undefined>(login.session);
  useEffect(() => {
    delete login.session;
    if (!session?.expires) return;
    const timer = window.setTimeout(
      () => setSession(undefined),
      Math.max(0, session.expires - Date.now()),
    );
    return () => window.clearTimeout(timer);
  }, [session, login]);
  return session ? (
    <Console session={session} logout={() => setSession(undefined)} />
  ) : (
    <SignIn login={login} onLogin={setSession} />
  );
}
const root = document.getElementById("root");
if (root)
  initialize()
    .catch(() => ({ error: "Could not load authentication. Reload to try again." }))
    .then((login) =>
      createRoot(root).render(
        <StrictMode>
          <App login={login} />
        </StrictMode>,
      ),
    );
