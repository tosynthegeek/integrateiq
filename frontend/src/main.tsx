import "@fontsource-variable/inter";
import "./style.css";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ArrowRight, Building2, GitFork, KeyRound, LogOut } from "lucide-react";
import { type FormEvent, StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { ApiError, client, type Profile } from "./api";
import { Dashboard } from "./Dashboard";
import { label } from "./format";
import { Incidents } from "./Incidents";
import { Operations } from "./Operations";

type Session = { token: string; profile: Profile };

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

function SignIn({ onLogin }: { onLogin: (session: Session) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = String(new FormData(event.currentTarget).get("token")).trim();
    setBusy(true);
    setError("");
    try {
      const profile = await client(token).profile();
      if (!profile.memberships.length) setError("You have no active organization memberships.");
      else onLogin({ profile, token });
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 401
          ? "Check your token and make sure local authentication is enabled."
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
        <p>Sign in to run payment checks and inspect workflow activity.</p>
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
        {error && <p role="alert">{error}</p>}
        <button className="primary" disabled={busy} type="submit">
          {busy ? "Connecting…" : "Sign in"} <ArrowRight size={17} />
        </button>
        <small>
          <KeyRound size={14} /> Your token stays in this tab until you reload or sign out.
        </small>
      </form>
    </main>
  );
}

function Console({ session, logout }: { session: Session; logout: () => void }) {
  const { profile, token } = session;
  const [membership, setMembership] = useState(profile.memberships[0]);
  const org = membership.organization.id;
  const [tab, setTab] = useState("Executions");
  const api = client(token, org);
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
                const next = profile.memberships.find((m) => m.organization.id === e.target.value);
                if (next) setMembership(next);
              }}
            >
              {profile.memberships.map(({ organization: o }) => (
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
        {["Executions", "Incidents", "Operations"].map((name) => (
          <button type="button" key={name} aria-pressed={tab === name} onClick={() => setTab(name)}>
            {name}
          </button>
        ))}
      </nav>
      {tab === "Operations" ? (
        <Operations
          key={org}
          api={api}
          membership={membership}
          viewer={profile.id}
          logout={logout}
        />
      ) : tab === "Incidents" ? (
        <Incidents key={org} api={api} membership={membership} />
      ) : (
        <Dashboard key={org} api={api} membership={membership} />
      )}
    </QueryClientProvider>
  );
}

function App() {
  const [session, setSession] = useState<Session>();
  return session ? (
    <Console session={session} logout={() => setSession(undefined)} />
  ) : (
    <SignIn onLogin={setSession} />
  );
}
const root = document.getElementById("root");
if (root)
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
