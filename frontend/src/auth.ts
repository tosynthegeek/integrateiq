import { OidcClient, WebStorageStateStore } from "oidc-client-ts";
import { client, type Profile } from "./api";

export type Session = { token: string; profile: Profile; expires?: number };
type Config =
  | { backend: "local_dev" | "disabled" }
  | { backend: "entra"; authority: string; client_id: string; scope: string };
export type Login = {
  local?: boolean;
  redirect?: () => Promise<void>;
  session?: Session;
  error?: string;
};

export async function signIn(token: string, expires?: number): Promise<Session> {
  const profile = await client(token).profile();
  if (!profile.memberships.length) throw new Error("No membership");
  return { token, profile, expires };
}

export async function initialize(): Promise<Login> {
  const callback = location.href;
  const returning = new URL(callback).searchParams.has("state");
  if (returning) history.replaceState(null, "", "/");
  const response = await fetch("/api/v1/auth/config", {
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) throw new Error("Authentication unavailable");
  const config: Config = await response.json();
  if (config.backend === "local_dev") return { local: true };
  if (config.backend !== "entra")
    return { error: "Authentication is disabled. Contact your administrator." };
  const oidc = new OidcClient({
    authority: config.authority,
    client_id: config.client_id,
    redirect_uri: `${location.origin}/`,
    scope: `openid profile ${config.scope}`,
    response_type: "code",
    response_mode: "query",
    stateStore: new WebStorageStateStore({ store: sessionStorage }),
    loadUserInfo: false,
  });
  const login: Login = {
    redirect: async () => {
      await oidc.clearStaleState();
      const request = await oidc.createSigninRequest({
        nonce: crypto.randomUUID(),
        prompt: "select_account",
      });
      location.assign(request.url);
    },
  };
  if (returning) {
    try {
      const result = await oidc.processSigninResponse(callback);
      if (!result.access_token || !result.expires_at || result.expires_at * 1000 <= Date.now())
        throw new Error();
      login.session = await signIn(result.access_token, result.expires_at * 1000);
    } catch {
      login.error = "Microsoft sign-in failed. Verify your account and organization access.";
    }
  }
  return login;
}
