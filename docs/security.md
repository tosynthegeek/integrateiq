# Security and access control

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

Authentication identifies the caller. A membership supplies permissions for one organization. The API checks the selected organization for each request. The [public walkthrough](development.md#publish-the-walkthrough-on-github-pages) contains synthetic snapshots and has no access to the authenticated console.

## Try local authentication

After migrating, seed the two demo organizations with the command for your setup.
Rerunning it preserves existing names and roles.

```sh
# Docker Compose
docker compose run --rm api python -m integrateiq.modules.identity.seed

# Or local Python
uv run --locked python -m integrateiq.modules.identity.seed
```

Set these values in your ignored `.env` file. These public example tokens
are for local testing only. Keep the server bound to localhost.

```dotenv
AUTH_BACKEND=local_dev
LOCAL_AUTH_TOKENS='{"alex":"demo-alex","sam":"demo-sam","tay":"demo-tay"}'
```

Restart the local Python process or run `docker compose up -d --wait api`.
Keep tokens in the authorization header. Omit them from URLs.

```sh
curl -i -H "Authorization: Bearer demo-alex" http://127.0.0.1:8000/api/v1/me
```

| Subject | North Store | South Store |
| --- | --- | --- |
| alex | Admin | Viewer |
| sam | Operator | No access |
| tay | No access | Admin |

`GET /api/v1/me` lists active memberships and permissions separately for
each organization. To rename a store, send `PATCH /api/v1/organizations/{id}`
with the organization ID from the profile and JSON such as `{"name":"North Shop"}`.
Only that organization's admins can rename it. Missing or invalid credentials
return 401, insufficient permissions return 403, and an inaccessible or disabled
organization returns 404.

Each rename and its audit event commit together. The event stores the actor,
organization, changed field names, timestamp and request correlation ID.
The database rejects edits to audit history. Memberships referenced by the
audit trail must be retained. JSON request logs use route templates and the
response's `X-Correlation-ID` to correlate events.

## Configure Microsoft Entra sign-in

The API supports a single directory with independent organization memberships.
Use two registrations in that directory. Configure the API for v2 access tokens
and expose the delegated scope `api://<api_id>/access_as_user`. Grant that
permission to the browser client and register its exact origin including the
trailing slash as a single-page application redirect URI. Serve the dashboard
and `/api/v1` on the same origin. See Microsoft's [SPA flow](https://learn.microsoft.com/en-us/entra/identity-platform/msal-authentication-flows)
and [claims validation guidance](https://learn.microsoft.com/en-us/entra/identity-platform/claims-validation).

Set the API environment and restart it. Use application IDs for the API and SPA.

```dotenv
AUTH_BACKEND=entra
ENTRA={"tenant_id":"<directory UUID>","api_id":"<API UUID>","client_id":"<SPA UUID>"}
LOCAL_AUTH_TOKENS={}
```

Provision the user in PostgreSQL with the trusted API access token's exact
`iss` and `sub` values, a new UUID and a display name. The issuer must be
`https://login.microsoftonline.com/<tenant_id>/v2.0`. A database administrator
must bootstrap the first admin membership for each organization. An existing
admin can then grant access to registered user IDs in **Operations**. Directory
membership alone grants no organization access. Local demo users are separate.

The browser reads public configuration from `GET /api/v1/auth/config` and uses
authorization code with PKCE. Only the redirect state and verifier use session
storage. The session ends on reload, expiry or app sign-out. Signing out of the
app leaves the Microsoft account session in place. The API verifies the
signature, issuer, times, API audience, tenant, client, delegated scope and
registered subject. Signing keys are cached per process for an hour with
refreshes for unknown key IDs limited to once every 30 seconds.

## Manage access and dead letters

After migration `0019`, open **Operations** in the dashboard. All routes below
require a bearer token and `X-Organization-ID`. List routes take `limit` (1–100)
and `after` (the last row's UUID).

- Admins can list memberships with `GET /api/v1/members` and change them with
  `PUT /api/v1/members/{user_id}`. Send `{"role":"operator","expected_revision":0}`
  to add an existing user. For edits, send the current revision and one of
  `viewer`, `operator`, `admin` or `null`. A null role revokes access and keeps
  history. A role restores it. The last active admin cannot be removed.
- All members can inspect `GET /api/v1/dead-letters`. Admins can send
  `POST /api/v1/dead-letters/{id}/redrive` with the displayed generation,
  for example `{"expected_generation":1}`. Only current, due delivery-limit
  failures on pending or retrying work qualify. A successful request (202)
  creates a fresh dispatch for the same execution and preserves the retry
  budget and any verification requirement. A stale action returns 409.
  Membership changes and redrives are audited.

The local queue records dead letters immediately. For Service Bus, run
`uv run --locked python -m integrateiq.workers.dead_letters --after 0` with the
same broker and database settings as the worker. Each invocation peeks at up
to 1,000 entries. Continue with the logged `after` sequence and periodically
rescan from zero to catch older messages that arrived late. The scan leaves
originals in the broker for separate retention management. Only messages
matching the original PostgreSQL dispatch enter tenant history. Malformed
messages stay with broker operators.
