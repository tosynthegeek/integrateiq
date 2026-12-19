# IntegrateIQ

For the managed deployment, see the [Azure release and recovery runbook](infra/README.md).
Local development uses Compose and the same PostgreSQL migrations.

IntegrateIQ is a multi-tenant integration and workflow orchestration project.
The current increment provides a FastAPI application, PostgreSQL storage,
local authentication, organization-scoped permissions, an audit trail,
versioned REST, SOAP, PostgreSQL, SQL Server and SFTP connections, declarative mappings, drafts
with fixture previews and immutable publication, and durable submission
through manual requests, signed webhooks and recurring UTC schedules.
The [synchronous gateway](#call-a-published-gateway) runs registered reads inline.
A separate worker publishes
pending work to the local PostgreSQL queue or Azure Service Bus, verifies
payments, creates ERP purchase orders, records them in a separate accounting
database and delivers shipment files over SFTP. It checks uncertain writes
against the destination using the original order ID. It also
[imports REST customers and SFTP shipments](#import-customers-and-shipments)
into PostgreSQL with resumable checkpoints and quarantine records. An optional
[SQL Server reporting workflow](#sync-customer-reports-to-sql-server) copies
the current customer data into a separate reporting database.
[Reconciliation](#reconcile-reports-and-shipment-files) checks customer
reports and confirmed shipment files for discrepancies.
The [React dashboard](#run-the-execution-dashboard)
submits manual payment checks and shows execution and attempt history.
[Incidents](#triage-incidents) group failures and findings with in-app alerts,
linked evidence and audited operator actions.
The API supports audited cancellation, same-version resume and linked replay.
Operators can [request a repair or corrected execution](#approve-a-repair-or-correction)
from the incident dashboard. The [Operations tab](#manage-access-and-dead-letters)
shows delivery failures and lets admins manage access and redrive eligible messages.
[Microsoft Entra sign-in](#configure-microsoft-entra-sign-in) and
[cited incident diagnosis](#diagnose-an-incident) are optional.

## Run the signed order demo

From the repository root, use Docker Compose and uv to run any scenario.
The [image build](#run-with-docker-compose) includes Microsoft's ODBC driver.

```sh
sh scripts/order-demo.sh happy
sh scripts/order-demo.sh sftp-denied
sh scripts/order-demo.sh erp-schema
```

Each command starts the local databases and partner simulators. The demo
uses the same integration test as CI. It runs FastAPI in process and drives
the worker one delivery at a time against a disposable PostgreSQL database.
It seeds North Store, registers the four connections and publishes a webhook
workflow assembled from the [order draft](examples/order-workflow.json),
[ledger step](examples/accounting-step.json) and
[shipment step](examples/shipment-step.json). No running API, worker,
Azure account or personal credentials are required.

Each run assigns fresh IDs to the [order event](examples/order-completed.json)
and signs its exact bytes using a temporary webhook secret. The demo checks
that a modified body fails authentication and a duplicate delivery returns
the first execution. It then checks the timeline and partner results in order.

1. REST confirms the seeded payment of USD 125.00.
2. SOAP creates one purchase order.
3. External PostgreSQL records one ledger entry with the ERP reference.
4. SFTP publishes one CSV with both references. The downloaded bytes must
   match the stored SHA-256 digest.

In `sftp-denied`, the simulator denies the first file metadata request for
an order ID of the form `HOLD-` followed by 32 lowercase hexadecimal digits.
This happens before publication. The demo checks that the run stops, no file
is present and the operator can review the remaining work. It simulates admin
approval for `deliver_shipment` alone, resumes the same execution and checks
that the first three steps and their call counts stay unchanged.

In `erp-schema`, the ERP now requires `CostCenter`, which the published
SOAP v1 contract cannot express. The test opens an incident and runs the
offline diagnosis fixture against the [approved guide](examples/contract-guide.json).
It verifies citations to both the failed attempt and the guide. Proposal
creation is blocked and no purchase order, ledger entry or shipment appears.
Recovery requires a compatible contract. For a failure that can be fixed
with a mapping alone, see [correct a failed mapping](#correct-a-failed-mapping).

The test removes its platform database and temporary copy of the demo SSH
credentials on exit. The partner containers and their synthetic records remain
in Compose. Rerun any command for a fresh order. Results appear in the
terminal and are isolated from the dashboard database.

## Local release check

Use a POSIX shell, Docker with Compose v2, uv, Node.js 22 and npm. Run from
the repository root. Review the [ODBC driver terms](#run-with-docker-compose)
before building. If you already have partner simulators running from an older
checkout, restart them to reload the mounted Python sources before testing.

```sh
sh scripts/release-check.sh
```

This installs locked dependencies, runs format and type checks, tests and
builds the frontend, installs the Chromium headless shell, starts the local
partners and runs pytest including both browser suites. It also evaluates
diagnosis using offline fixtures. On Linux install Playwright's system
dependencies if needed (see [browser checks](#frontend-and-browser-checks)).
The [two-tenant benchmark](benchmarks/README.md) runs separately.

For all five workflows, review the [two additional Microsoft licenses](#test-both-adapters-locally).
If you accept both, use `ACCEPT_EULA=Y sh scripts/release-check.sh` to include
SQL Server reporting and the Service Bus emulator. The check leaves the
Compose partners running. It does not deploy to Azure.

| Workflow | Focused check after local setup |
| --- | --- |
| Signed webhook through payment, ERP, ledger and shipping | `sh scripts/order-demo.sh happy` |
| Manual REST payment check and SOAP order | `TEST_ERP_SIMULATOR=1 uv run --locked pytest -q tests/integration/test_orders.py -k create_and_explicit_lookup` |
| REST customer changes into PostgreSQL | `TEST_IMPORTS=1 uv run --locked pytest -q tests/integration/test_imports.py -k tied_cursor_snapshot` |
| SFTP shipment CSV into PostgreSQL | `TEST_IMPORTS=1 uv run --locked pytest -q tests/integration/test_imports.py -k shipment_ties` |
| PostgreSQL customers into SQL Server and report reconciliation | `ACCEPT_EULA=Y sh tests/sqlserver/run.sh` |

To check an approved correction that reuses a successful payment read, run
`TEST_ERP_SIMULATOR=1 uv run --locked pytest -q tests/integration/test_orders.py -k corrected_version`.
The [Azure runbook](infra/README.md) covers separate deployment and recovery checks.

## Reset synthetic orders

Wait for local demos and benchmarks to finish. Leave the partner containers
running. Preview counts before deleting anything.

```sh
uv run --locked python scripts/reset-demo.py
```

To apply the reset, run `uv run --locked python scripts/reset-demo.py --apply`.
This deletes matching ERP request records, ledger rows,
shipment CSVs and hold markers for North and South in local Compose.
Reserve `BENCH-` followed by 32 lowercase hex digits and `PO-d3a0`,
`HOLD-d3a0` or `SCHEMA-d3a0` followed by 28 lowercase hex digits for these
tests. Any matching orders in those two demo tenants are in scope. The reset
leaves the platform database, SSH keys and volumes intact. Each store is
cleaned independently. If interrupted, preview again and repeat as needed.

## Run with Docker Compose

The API image includes Microsoft ODBC Driver 18 for the SQL Server
connector. The build uses `ACCEPT_EULA=Y` as described in the
[Microsoft installation guide](https://learn.microsoft.com/en-us/sql/connect/odbc/linux/installing-the-microsoft-odbc-driver-for-sql-server-on-linux).
Review the license terms before building.

```sh
docker compose up -d --wait postgres
docker compose build api
docker compose run --rm api alembic upgrade head
docker compose up -d --wait --wait-timeout 60 api
docker compose exec -T api python - < tests/smoke_runtime.py
```

The same non-root image runs both the migration command and the API. Run the
migration once before starting the API. The smoke test checks the packaged
drivers and both health endpoints. It needs no external SQL Server.

The API is available at [localhost port 8000](http://127.0.0.1:8000/docs).
Compose connects it to the local database over the project network. Use
`docker compose stop api` before running the API directly on the same port.

## Run with a local Python environment

Use Python 3.14, uv and Docker Compose. CI uses uv 0.11.16.
Run these commands from the repository root with Docker running.

```sh
uv sync --locked
docker compose up -d --wait postgres
uv run --locked alembic upgrade head
uv run --locked integrateiq
```

Open [the API docs](http://127.0.0.1:8000/docs) or check both probes.

```sh
curl --fail http://127.0.0.1:8000/health/live
curl --fail http://127.0.0.1:8000/health/ready
```

Liveness checks whether the API responds. Readiness checks that PostgreSQL
can query identity, audit, connection, workflow, submission and queue tables within
two seconds. It returns HTTP 503 if the database is unreachable or the
required tables are missing. The API
does not apply migrations on startup.

Stop the API with Ctrl+C. Use `docker compose stop postgres` to stop the
database and keep its data in the project volume.

## Configuration

Defaults work with Compose. To customize them, copy `.env.example` to `.env`.
Environment variables take precedence over the file.

| Variable | Behavior |
| --- | --- |
| `AZURE` | Structured managed identity, storage, vault and optional timer and partner bindings. Terraform supplies these values for hosted environments. |
| `TELEMETRY_BACKEND` | Defaults to `disabled`. Use `console` for local spans and metrics, or `azure` with `APPLICATIONINSIGHTS_CONNECTION_STRING`. |
| `TRACE_SAMPLE_RATIO` | Root trace sampling probability from 0 to 1. Defaults to 0.1. |
| `APP_ENV` | Defaults to `development`. Also accepts `test`, `staging` and `production`. |
| `APP_DEBUG` | Defaults to false. Allowed only in development and test. |
| `BROKER_BACKEND` | Worker transport. Defaults to `local` (PostgreSQL). Choose `emulator` for host Python with the loopback emulator or `service_bus` for Azure. |
| `SERVICE_BUS_QUEUE` | Queue name for the emulator or Azure. Defaults to `executions`. |
| `SERVICE_BUS_NAMESPACE` | Required for `service_bus`. Supply the namespace name without a domain or connection string. |
| `AI_BACKEND` | Defaults to `disabled`. [Select a provider](#switch-ai-providers) for diagnosis and assistant questions. |
| `RETRIEVAL_BACKEND` | Defaults to `postgres` keyword retrieval. The `azure` option requires Azure AI Search and Azure embeddings. |
| `AUTH_BACKEND` | Defaults to `disabled`, so protected routes reject all credentials. Use `local_dev` only in development or test, or `entra` for Microsoft sign-in. |
| `ENTRA` | JSON with the directory, API and SPA application IDs. Required for `entra`. |
| `LOCAL_AUTH_TOKENS` | JSON object mapping synthetic user subjects to distinct bearer tokens. Defaults to an empty object. |
| `LOCAL_WEBHOOK_ENDPOINTS` | Local endpoint registrations keyed by UUID. Defaults to an empty object. Each binds one organization, workflow and signing secret. |
| `LOCAL_STORAGE_PATH` | Directory for large inputs. Defaults to `.local/storage` for host Python. Compose uses the `input_data` volume at `/app/.local/storage`. |
| `DATABASE_URL` | SQLAlchemy `postgresql+asyncpg` URL for the API and Alembic. Defaults to the local Compose database on 127.0.0.1 port 55432. |
| `REST_ALLOWED_ORIGINS` | JSON list of exact origins. Defaults to empty. The Compose API permits only the payment simulator. |
| `SOAP_ALLOWED_ORIGINS` | JSON list of exact SOAP origins. Defaults to empty. Compose approves only the ERP simulator. |
| `ACCOUNTING_HOST` | The host process uses `127.0.0.1` on port 55433. Compose uses `external-postgres` on port 5432. |
| `LOCAL_POSTGRES_CREDENTIALS` | Development and test passwords keyed by organization ID and secret reference. Defaults to empty. The demo grants North Store the `ledger` reference. |
| `LOCAL_SQLSERVER_CREDENTIALS` | Development and test passwords keyed by organization ID and secret reference. The Compose API and worker give North Store the `reports` reference. |
| `SFTP_HOST` | Host Python uses `127.0.0.1` on port 18082. Compose uses `logistics-sftp` on port 8022. |
| `LOCAL_SFTP_KEYS` | Development and test key directory. Each organization has a UUID subdirectory with a trusted `host.pub` and private `logistics.key`. Defaults to disabled. |
| `LOCAL_REST_CREDENTIALS` | Development-only HTTP credentials for REST and SOAP. JSON mapping from organization ID to named credentials. Each has an `origin`, `auth_type` and secret `value`. Defaults to an empty object. |

Compose credentials are for local development and tests only. Changing
`DATABASE_URL` changes where Alembic applies migrations. Confirm the target
before running migration commands.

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

## Try a REST connection

Start the REST simulator and run the payment smoke test after setting
up the Compose API above.

```sh
docker compose up -d --build --wait payment-rest
docker compose exec -T api python - < tests/smoke_payments.py
curl --fail http://127.0.0.1:18080/payments/pay-001
```

The simulator provides a paid payment (`pay-001`) and a pending payment
(`pay-002`). Unknown IDs return 404. The connection check only calls
`GET /health`. The worker reads `GET /payments/{payment_id}` without charging
or updating the payment.

With local authentication enabled, open [the API docs](http://127.0.0.1:8000/docs),
authorize with `demo-alex` and get the North Store organization ID from
`GET /api/v1/me`. Supply that ID as `X-Organization-ID` for each connection
route. The server checks the caller's admin permission in that organization.

| Method and path | Request |
| --- | --- |
| POST `/api/v1/connections` | `{"name":"Payments","base_url":"http://payment-rest:8080","timeout_seconds":5}` |
| GET `/api/v1/connections` | Optional `limit` (1–100) and `after` (last ID of previous page) |
| GET `/api/v1/connections/{id}` | Current configuration or `?revision=1` |
| POST `/api/v1/connections/{id}/test` | No body. Optional `?revision=1` |
| PATCH `/api/v1/connections/{id}` | `{"expected_revision":1,"timeout_seconds":3}` |
| PATCH `/api/v1/connections/{id}` | `{"expected_revision":2,"enabled":false}` |

For a host Python API, use `http://127.0.0.1:18080` as the base URL and
set `REST_ALLOWED_ORIGINS` as shown in `.env.example`. These two simulator
origins only work in development and test without credentials. Other targets
require an explicitly approved HTTPS hostname on port 443, without a path,
port suffix, query or fragment. For a credentialed host connection, send
`auth_type` (`bearer` or `api_key`) and its `secret_ref`. Credentials must
match the tenant, authentication type and exact origin. The API stores only
the reference. API keys use the `X-API-Key` header.

Changes create immutable revisions. A stale edit returns 409. The enabled
flag always reflects current state, including when inspecting an old revision.
Disabling blocks new checks across all revisions. An in-flight check may finish.
Checks have a 1–10 second deadline, reject redirects and return only `healthy`
and `reason` for completed probes. A second simultaneous check of the same
connection on one API process returns 409.

## Preview an order mapping in Python

[The order example](examples/order-mapping.json) describes the data rules
for a payment lookup and an ERP purchase order. Run this example in the
repository root after `uv sync --locked`. It uses fixtures and performs no
network calls or database writes.

```sh
uv run --locked python - <<'PY'
from pathlib import Path
from integrateiq.modules.mapping import MappingPlan, check_output, prepare

plan = MappingPlan.model_validate_json(Path("examples/order-mapping.json").read_text())
verify, purchase = plan.steps
event = {
    "order_id": "order-001", "customer": {"name": "  Alex  "},
    "payment_id": "pay-001", "total_minor": 12500, "currency": "USD",
}
payment = {
    "payment_id": "pay-001", "status": "paid",
    "amount_minor": 12500, "currency": "USD",
}
print(prepare(verify, event, {}))
check_output(verify, event, {}, payment)
print(prepare(purchase, event, {verify.id: payment}))
PY
```

The purchase order contains `"Amount": "125.00"` and `"CustomerName": "Alex"`.
Changing the payment ID, paid status, minor-unit amount or currency raises
`MappingError` before the example prepares the purchase order.

### Rule semantics

- Validate the complete, ordered `MappingPlan` first. Dotted source paths
  start at `event` or `steps.<earlier_id>.output`. Only a post-call `assert`
  may reference the current step. Dotted target names create nested objects.
- `prepare` checks the event against `source_schema`, evaluates `when`, maps
  the fields and validates `target_schema`. A skipped step returns `None`.
  `check_output` checks each assertion before the caller accepts the result.
- A missing field takes its default or is omitted. Explicit null is preserved.
  Required fields reject missing or null results. Scalar values are strings,
  integers and booleans. Use `items` and an explicit `max_items` (1–1000)
  for a single level of record lists, with paths such as `item.sku`.
- Conditions support `exists`, `left` with `equals` or `equals_from`, and
  `and` or `or` groups up to eight levels. Presence includes null. Equality
  requires matching scalar types, so `true` differs from `1`.
- Text transforms include `strip`, `lower`, `upper` and `enum` with an
  `args.values` dictionary. `boolean` accepts booleans, 0/1 and corresponding
  text, including true/false. `date` emits ISO dates. `datetime` requires
  an offset and emits UTC.
- `decimal`, `minor_units_to_decimal` and `decimal_to_minor_units` require
  `args.scale` (0–9). Supply integer minor units or decimal text for major
  units. Decimal results use fixed-scale strings. Floats and conversions
  that would discard nonzero digits fail.
- Contracts use a restricted offline subset of JSON Schema 2020-12 for object
  properties, required fields, arrays, scalar types, size and numeric bounds,
  enums and constants. Unsupported keywords and external references fail
  during plan validation.

## Save, preview and publish a workflow

Use the [API docs](http://127.0.0.1:8000/docs) with the admin token and
`X-Organization-ID` from the REST connection walkthrough. The following
requests use a new workflow and a payment connection in the same organization.
All workflow management routes currently require the `workflows:publish`
permission.

1. Send `POST /api/v1/workflows` with `{"name":"Verify order payment"}`.
   The response includes the workflow ID and draft revision 0.
2. Send `PUT /api/v1/workflows/{id}/draft` using
   [the payment draft](examples/payment-workflow.json). Replace the all-zero
   `connection_id` and set `connection_revision` to the revision you reviewed.
   The first save returns draft revision 1.
3. Send `POST /api/v1/workflows/{id}/validate` with `{"expected_revision":1}`.
4. Send `POST /api/v1/workflows/{id}/dry-run` with
   [the event and payment fixture](examples/payment-preview.json).
   The payment step should pass. Change the fixture status to `pending`
   to see the paid-status assertion fail. Validation and previews only
   read platform state. They make no partner calls and store no fixture data.
5. Send `POST /api/v1/workflows/{id}/publish` with `{"expected_revision":1}`.
   Read the snapshot at `GET /api/v1/workflows/{id}/versions/1`.

Use `GET /api/v1/workflows/{id}` to retrieve the editable draft. Include
its current `draft_revision` as `expected_revision` when saving, validating,
previewing or publishing. A stale revision returns 409. Resaving unchanged
content keeps the revision. Republishing the same draft returns the same
version. Each published version includes its mappings, schemas, conditions,
assertions, trigger, retry policy and exact connection references. A disabled
connection blocks validation, preview and publication even for an old pin.

`GET /api/v1/workflows` lists summaries with `limit` and `after` (workflow ID).
`GET /api/v1/workflows/{id}/versions` lists published versions newest first
with `limit` and `before` (version number).

A workflow can read payments and look up or create ERP purchase orders.
For previews, supply a fixture keyed by step ID for each read that runs.
The preview validates the mapped order and builds its XML offline. Omit
fixtures for writes and skipped steps. Choose `{"type":"manual"}`,
`{"type":"webhook","event_type":"order.completed"}` or a
[UTC schedule](#schedule-a-workflow). Publication configures the trigger.
The worker handles execution separately.

## Create a purchase order through SOAP

Start the simulators with the Compose API and migrated PostgreSQL database.
The smoke test creates and retrieves one synthetic order.

```sh
docker compose up -d --build --wait api payment-rest erp-soap
docker compose exec -T api python - < tests/smoke_orders.py
```

1. With the same organization and authentication as the payment walkthrough,
   create an ERP connection with `POST /api/v1/connections` and
   `{"name":"Orders","protocol":"soap","base_url":"http://erp-soap:8080"}`.
   Host Python uses `http://127.0.0.1:18081` and the two allowlists in
   `.env.example` for both API and worker.
2. Create a new workflow. Save [the order draft](examples/order-workflow.json)
   with your payment and ERP connection IDs in place of the zeros and ones.
   Pin the appropriate revision of each connection.
3. Preview with [the order fixture](examples/order-preview.json). Verify
   that the amount is `125.00` and the customer is `A & B`. Publish revision 1.
4. [Start the worker](#run-the-worker) and [submit a manual run](#manual-run)
   using a fresh idempotency key and only the fixture's `event` object.
   Inspect `GET /api/v1/executions/{execution_id}`. The worker verifies the
   payment ID, paid status, amount and currency before sending an order.

For a recovery test, use a new order ID such as `DROP-001`. The simulator
commits the order and closes the socket before replying. Expect a write
with an unknown outcome followed by a successful lookup. Check the counters
using the same organization ID. A fresh test should show one create, one
lookup and one saved order. The simulator stores synthetic data in its own
SQLite file on the `erp_data` volume so it survives restarts. Use a new
order ID for each independent test. The platform ledger stays in PostgreSQL.

```sh
curl --fail http://127.0.0.1:18081/stats/DROP-001 -H "X-Organization-ID: $ORGANIZATION_ID"
```

An ID starting with `REJECT-` returns a definitive business fault.
Use a fresh `SCHEMA-` ID to simulate an ERP that requires `CostCenter`,
a field absent from the v1 request. Its explicit `SchemaMismatch` fault
opens a `soap_contract_mismatch` incident without creating an order. A pending
payment (`pay-002`) stops the workflow before any ERP request. The simulator
trusts the organization header for testing and should stay on loopback.

The packaged `orders-v1` WSDL and XSD define SOAP 1.1 document/literal
`CreatePurchaseOrder` and `GetPurchaseOrder` at `POST /orders`. This contract
uses USD and two decimal places. It accepts one body, up to 16 KiB, and
rejects DTDs, external references and unapproved imports. Workflows cannot
supply XML or contract URLs. A standalone lookup maps only `PurchaseOrderID`
from `event.order_id`. Its preview fixture includes all four order fields and
the ERP's `Reference`. This version supports HTTP authentication. WS-Security
and additional partner contracts remain future work.

## Record an order in external PostgreSQL

The demo uses a second PostgreSQL 18 service with its own credentials,
database and volume. The platform database remains on port 55432.
[The accounting schema](simulators/accounting.sql) initializes once on the
first start of the external volume. Platform migrations never touch it.

```sh
docker compose up -d --build --wait api payment-rest erp-soap external-postgres
docker compose exec -T api python - < tests/smoke_accounting.py
docker compose up -d --build worker
```

The smoke test submits the same synthetic entry twice and checks that both
responses and the lookup have the same reference. For host Python, set
`ACCOUNTING_HOST` and `LOCAL_POSTGRES_CREDENTIALS` as in `.env.example` on
both the API and worker.

1. Follow the [SOAP walkthrough](#create-a-purchase-order-through-soap) to set
   up North Store's payment and ERP connections.
2. As `demo-alex`, send `POST /api/v1/connections` with
   `{"name":"Ledger","protocol":"postgresql","target":"accounting","secret_ref":"ledger"}`.
   Check the connection with `POST /api/v1/connections/{id}/test`.
   The probe inspects the expected SQL types and read access without writing.
3. Create a new workflow from the [order draft](examples/order-workflow.json).
   Append [the accounting step](examples/accounting-step.json) to
   `definition.steps`. Replace all three connection IDs and pin their revisions.
4. Save and preview with [the order fixture](examples/order-preview.json).
   The third step should show `12500` minor units and a placeholder ERP
   reference. Preview uses fixtures only. Publish and submit the event with
   a fresh order ID, then inspect the timeline.
5. Submit the same event with a different submission key. Payment is checked
   again. The ERP and accounting steps should show `reuse`. A replay preview
   lists both possible writes in order, `create_purchase_order` then
   `record_accounting`.

The connector binds all values to fixed statements. The lookup operation
`{"type":"sql_lookup","resource":"order_ledger","key":"order_id"}` takes only
a required `order_id` mapped from `event.order_id`. It reads at most one
row for the current organization in a read-only transaction. For a lookup
preview, provide the entry's five fields and a UUID `reference` under the
lookup step's fixture key.

A write requires a verified payment and a confirmed, unconditional ERP
create. Amounts use integer USD cents. The transaction inserts once per
organization and order ID, then reads back and compares every business
field before committing. A repeat with different content fails without
changing the saved entry. A lost commit reply triggers a lookup using the
original order ID. An inconclusive lookup stops the workflow for review.

Each operation opens one short-lived external connection with a 1–10 second
timeout. This keeps credentials and transaction state isolated at the cost
of a connection handshake per operation. The demo role can read and insert
ledger rows. It cannot update or delete them. The worker sets the tenant
inside each transaction for the row-level policy and also filters by tenant.
This shared test role trusts the worker to set the tenant correctly. Its
local passwords and non-TLS connection are limited to development and test.
This simulator stays local. The Azure profile authenticates the separate platform database using managed identity and verified TLS.

## Deliver a shipment over SFTP

Start with the [accounting walkthrough](#record-an-order-in-external-postgresql).
The local simulator generates separate Ed25519 client keys for North Store
and South Store on first boot. It keeps a shared private host key and a
separate shipment directory for each tenant in `sftp_data`.
The API and worker mount the separate `sftp_keys` volume read-only.

```sh
docker compose up -d --build --wait api logistics-sftp
docker compose exec -T api python - < tests/smoke_sftp.py
docker compose up -d --build worker
```

For host Python, copy the demo credentials once from the trusted local
container and set `LOCAL_SFTP_KEYS=.local/sftp-keys` on both processes.
Keep this ignored directory private. A changed host key blocks connections.

```sh
mkdir -p .local/sftp-keys
docker compose cp logistics-sftp:/app/.local/sftp-keys/. .local/sftp-keys/
```

1. As North Store's `demo-alex`, send `POST /api/v1/connections` with
   `{"name":"Logistics","protocol":"sftp","target":"shipments","secret_ref":"logistics"}`.
   Use `POST /api/v1/connections/{id}/test` to check the host key, client
   authentication and directory access.
2. Append [the shipment step](examples/shipment-step.json) after
   `record_accounting` and pin the new connection ID and revision. The ERP
   and ledger references must come from the same order's unconditional writes.
3. Save and preview with [the order fixture](examples/order-preview.json).
   Preview uses placeholder references and makes no partner calls. Publish
   and submit with a fresh order ID. A replay requires approval for all
   three writes. Confirmed writes reuse their stored proof.

The only destination is `shipment-<order_id>.csv` in the partner directory.
IDs and listing prefixes accept 1–64 ASCII letters, digits, underscores and
hyphens, with no leading hyphen. Each file contains a UTF-8 header
`order_id,customer_name,erp_reference,ledger_reference` and one row with
CRLF line endings. The connector rejects noncanonical CSV, unsafe spreadsheet
values, links and files over 4096 bytes.

| Read operation | Required mapping | Preview fixture |
| --- | --- | --- |
| `{"type":"sftp_list","format":"csv"}` | `prefix` | `{"files":["shipment-PO-001.csv"]}` |
| `{"type":"sftp_download","format":"csv"}` | `order_id` matching the event | One object with the four CSV fields |

Listing scans at most 512 entries and returns up to 100 sorted matches.
Exceeding either limit fails the step. Downloads also return a SHA-256 digest
as `sha256` for assertions.

The worker verifies a hidden temporary file, then uses SFTP v3 rename
with no overwrite and reads back the final bytes. A matching existing file
counts as delivered. Different content blocks delivery. If the rename reply
is lost, the worker checks the final file before proceeding. Inconclusive
verification leaves the execution in `outcome_unknown` for review.
This requires a server that honors no-overwrite rename and retains the file
for verification. The digest proves delivery only. Partner processing needs
separate acknowledgment. A disconnect can leave a hidden `.part` file
that listings ignore and the partner may need to clean up.

## Run the execution dashboard

Use Node.js 22.13 or later in the 22.x line. For the Compose setup, first
[enable local authentication and seed the demo users](#try-local-authentication).
As `demo-alex` in North Store, [create a payment connection](#try-a-rest-connection)
to `http://payment-rest:8080` and [publish the manual example](#save-preview-and-publish-a-workflow).
Start the services from the repository root after applying the migrations.

```sh
docker compose up -d --build --wait api payment-rest
docker compose up -d --build worker
cd frontend
npm ci
npm run dev
```

Open [the dashboard](http://127.0.0.1:5173) and sign in with `demo-sam`.
Vite proxies `/api/v1/` to the local API on port 8000. The access token
stays in memory. Reloading or signing out clears the session. These demo
tokens are for local development only.

1. Select **Run payment check**, choose the published workflow and enter
   `pay-001`, `12500` minor units and `USD`. Review the details and confirm.
2. Inspect the attempts, HTTP statuses and trace IDs. The worker should
   report success. Repeat with `pay-002` to see a failed verification.
3. Filter by status or workflow and select a run to see its timeline.
   The dashboard polls active details every two seconds and stops at a
   terminal state. While the tab is active, history refreshes every 2.5
   seconds with active runs and every 15 seconds otherwise.
4. Sign in as `demo-alex` and switch to South Store to try the viewer role.
   Switching organizations clears the selection and filters.

The dashboard uses `GET /api/v1/workflows/published` with `limit` and `after`
to retrieve IDs, names, current versions, trigger types and the `payment_only`
flag. The **Executions** shortcut shows manual payment checks. **Workflows**
accepts JSON events for all published manual workflows.

### Configure and recover an order from the dashboard

1. Start the Compose API, worker, `payment-rest` and `erp-soap`. As a North
   Store admin, open **Connections**. Register REST at `http://payment-rest:8080`
   and SOAP at `http://erp-soap:8080`. Test the saved connections and copy
   their IDs and revisions. Only enter secret aliases in credential fields.
2. Create a workflow in **Workflows**. Paste the `definition` object from
   [order-workflow.json](examples/order-workflow.json) into the draft. Set
   each step's connection ID and revision. Save and validate the draft.
   Use `event` and `fixtures` from [order-preview.json](examples/order-preview.json)
   for a dry run. Publish and inspect the version history.
3. In **Manual run**, select the published version, paste just the event with
   a fresh order ID and confirm. The execution timeline opens automatically.
   An unconfirmed submission can be retried with its original key.
4. For a local failure drill, disable the SOAP connection after publication,
   submit another event, inspect the failure, then enable the connection.
   Preview resume on the failed run. Check the listed writes before an admin
   authorizes recovery. Operators can preview. Cancellation remains subject
   to the execution state. **Preview replay** creates a plan for a linked run.
5. **Overview** shows 24-hour metrics and live queue health. **Reconciliation**
   lists rules, run history and findings. Admins can edit rule JSON and
   operators can start checks. Open **Incidents** to review repair proposals.
   **Settings** lets admins rename an organization and page through
   `GET /api/v1/audit` using `after` and `limit`. Audit entries show field names,
   actor and resource IDs, timestamps and correlation IDs. Values stay private.

## Submit a workflow

Both routes return HTTP 202 with `execution_id`, `status` and the pinned
`workflow_version` after PostgreSQL commits the receipt, pending execution
and outbox entry together. Start the [worker](#run-the-worker) to process them.

### Manual run

Publish the manual example above. Supply the organization and workflow IDs
as shell variables. Admins and operators can submit the event directly.
The dashboard sends the optional `Expected-Version` header to ensure a new
run uses the version the operator reviewed. A changed version returns 409.
If a response is lost, **Retry submission** in the same dialog reuses the
original idempotency key. A previously accepted request returns its original
execution even after republication.

```sh
curl -i "http://127.0.0.1:8000/api/v1/workflows/$WORKFLOW_ID/executions" \
  -H "Authorization: Bearer demo-sam" \
  -H "X-Organization-ID: $ORGANIZATION_ID" \
  -H "Idempotency-Key: order-42" \
  -H "Content-Type: application/json" \
  -d '{"payment_id":"pay-001","total_minor":12500,"currency":"USD"}'
```

### Call a published gateway

Apply migration `0019` and restart the API and workers. Follow the payment
publication steps with a new workflow and set `definition.trigger` to
`{"type":"gateway"}`. Use its workflow UUID as the operation ID. Admins
and operators can call one unconditional payment read or SOAP
`GetPurchaseOrder` lookup. The published workflow fixes the connection,
operation and mapping. Requests cannot supply a destination.

```sh
curl -i "http://127.0.0.1:8000/api/v1/gateway/$WORKFLOW_ID" \
  -H "Authorization: Bearer demo-sam" \
  -H "X-Organization-ID: $ORGANIZATION_ID" \
  -H "Idempotency-Key: check-42" \
  -H "Expected-Version: 1" \
  -H "Content-Type: application/json" \
  -d '{"payment_id":"pay-001","total_minor":12500,"currency":"USD"}'
```

A SOAP lookup takes `{"order_id":"PO-42"}` and omits customer names from the
reply. The JSON limit is 64 KiB. The inline execution has a five-second budget
and one attempt. Successful reads return 200, failed reads 502 and timeouts
504. The reply includes the execution ID and, once an attempt starts, a trace ID.

If the reply is lost, repeat the same request with the same key and identity.
The key is scoped to the organization, operation and caller. An in-flight
duplicate returns 202. A completed request returns its recorded outcome.
A changed payload or conflicting optional `Expected-Version` returns 409.
The worker expires abandoned calls without resending them. Use a fresh key
only for a deliberate new read.

### Local signed webhook

Publish a workflow with `{"type":"webhook","event_type":"order.completed"}`.
In the ignored `.env`, replace the placeholders below with a new endpoint
UUID, the owning organization and workflow UUIDs, and a unique random
secret of at least 32 characters. Keep the endpoint ID stable across
publications and secret rotation. Restart the API after changing registrations.
Webhook authentication works independently of local user tokens.

```dotenv
LOCAL_WEBHOOK_ENDPOINTS='{"<endpoint-uuid>":{"organization_id":"<org-uuid>","workflow_id":"<workflow-uuid>","secret":"<random-secret>"}}'
```

Run this example from the repository root using `uv run --locked python`.
The signing input is the lowercase hyphenated endpoint UUID, a dot, the
Unix timestamp in seconds, another dot and the exact body bytes. The API
checks the timestamp within five minutes and verifies HMAC-SHA256 before
parsing JSON. Sign each retry again with the same event ID.

```python
import hmac
import json
import time
import httpx
from integrateiq.core.config import Settings

endpoint, registration = next(iter(Settings().local_webhook_endpoints.items()))
secret = registration.secret.get_secret_value().encode()
body = json.dumps(
    {
        "id": "evt-42",
        "type": "order.completed",
        "data": {"payment_id": "pay-001", "total_minor": 12500, "currency": "USD"},
    }
).encode()
timestamp = str(int(time.time()))
signed = f"{endpoint}.{timestamp}.".encode() + body
signature = hmac.new(secret, signed, "sha256").hexdigest()
response = httpx.post(
    f"http://127.0.0.1:8000/webhooks/v1/{endpoint}",
    content=body,
    headers={
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature": f"sha256={signature}",
    },
)
print(response.status_code, response.json())
```

### Retry and storage rules

- Use 1–128 ASCII letters, digits, underscores, dots, colons or hyphens for
  the manual key or webhook event ID. Each key belongs to one organization
  and one trigger (manual workflow or webhook endpoint). Retry with the
  same key after a timeout or 503. An identical event returns its original
  execution even after republication. Changed input or event type returns 409.
  JSON property order and whitespace do not affect matching.
- Send a UTF-8 JSON object up to 1 MiB with unique keys and at most 32
  nested containers. Use integer numbers or decimal strings. The event
  must satisfy the published source schemas. Use synthetic data only.
- The receipt stores the normalized event's SHA-256 digest and size.
  Events up to 64 KiB stay in PostgreSQL. Larger events use a tenant-specific
  file, written once and verified before commit. Preserve the storage
  directory alongside the database. Host Python and Compose have separate
  storage by default. A failed commit can leave an unreferenced file.
  Automatic cleanup is pending because a lost commit response can also
  mean the transaction succeeded.

## Schedule a workflow

Apply migrations through head before running the API, scheduler or worker.
Each workflow has one trigger. To try a recurring read, follow the
[publication walkthrough](#save-preview-and-publish-a-workflow) with a new
payment workflow. Replace `definition.trigger` with the contents of
[payment-schedule.json](examples/payment-schedule.json). Save, preview
using the matching payment fixture and publish.

The first payment check is due 60 seconds after publication. Start the
[worker](#run-the-worker) and run the scheduler in a separate terminal.

```sh
docker compose run --rm worker python -m integrateiq.workers.scheduler
```

For host Python, use `uv run --locked python -m integrateiq.workers.scheduler`.
Add `--once` to either command for one batch. Continuous mode checks every
five seconds when idle and immediately checks again after a full batch.
The local command talks directly to PostgreSQL. The [Azure timer](timer/function_app.py) requests a single authenticated batch
per minute using the same scheduler logic.

Use `GET /api/v1/workflows/{id}/schedule` with the usual tenant headers to see
the pinned version, next due time, last due time and decision. The endpoint
omits the input. A paused timer has a null `next_due_at`. Use
`GET /api/v1/executions?workflow_id={id}` to inspect the resulting runs.
The dashboard shows scheduled runs in history. Its manual form excludes them.

### Schedule rules

| Field | Behavior |
| --- | --- |
| `timezone` | Only `UTC` is supported. PostgreSQL provides the clock. |
| `interval_seconds` | Integer from 60 to 31,536,000. Each due time follows the original interval even if processing starts late. |
| `cron` | Use instead of an interval. Five numeric fields specify minute, hour, day of month, month and weekday. For example, `0 9 * * 1-5` runs weekdays at 09:00 UTC. |
| `event` | Static JSON object, up to 64 KiB, validated against each step's source schema. It is saved with the workflow version. Keep credentials out of it. |
| `missed_run_policy` | When two or more occurrences are due, `latest` (default) enqueues only the most recent one. `skip` discards the entire backlog. A single due occurrence runs under either policy. |
| `overlap_policy` | By default `forbid` skips the current occurrence if the workflow has a pending, running, retrying or unresolved execution. This also guards resume and replay. Use `allow` only for independent runs. |
| `enabled` | Defaults to true. Publish false to pause future dispatch. Previously accepted runs retain their pinned versions. |

Changing the interval or cron expression, or re-enabling a timer, calculates
a new first due time from publication. Other edits preserve the next due time.
Publishing a different trigger removes the timer. Downgrading to `0010` is
blocked while schedule drafts, versions, timers or receipts exist.

Each tick locks up to 25 due workflows and skips locked rows. The workflow ID
serves as the stable schedule ID. Within the organization, the schedule ID and
UTC due time identify a unique occurrence. PostgreSQL commits the receipt,
execution, outbox entry and next due time together. A failed transaction
leaves the batch due. Timer decisions are `dispatched`, `coalesced`, `missed`
or `overlap`. Only the latest decision is retained on the timer. Advancing
the timer makes no claim about processed data or synchronization checkpoints.

## Import customers and shipments

Start the [platform database and API](#run-with-docker-compose) with migration
`0012`. A fresh external PostgreSQL volume initializes both accounting and
import tables. For an existing volume, apply the additive setup once with
the second command below. It is safe to repeat.

```sh
docker compose up -d --build --wait payment-rest external-postgres logistics-sftp
docker compose exec -T external-postgres psql -U accounting_owner -d accounting -v ON_ERROR_STOP=1 < simulators/imports.sql
docker compose up -d --build worker
```

Use the [publication walkthrough](#save-preview-and-publish-a-workflow)
to create a separate workflow for each example. Replace the `1111…` ID
with the [REST](#try-a-rest-connection) or [SFTP](#deliver-a-shipment-over-sftp)
connection and `2222…` with the [ledger connection](#record-an-order-in-external-postgresql).
Pin the corresponding revisions. Preview validates the mapping offline.
Submit these events with a fresh idempotency key for each intended run.

| Draft | Manual event | Result |
| --- | --- | --- |
| [Customer PUT](examples/customer-put.json) | `{"partition":"north","customer_id":"c1","updated_at":1735689600,"name":"Ana"}` | Store one immutable version on the local REST partner. |
| [Sync customers](examples/sync-customers.json) | `{"partition":"north"}` | Merge the newest version of each customer into `accounting.customers`. |
| [Import shipments](examples/import-shipments.json) | `{"partition":"PO-"}` | Read [shipment files](#deliver-a-shipment-over-sftp) whose order IDs start with `PO-` and insert them into `accounting.shipments`. |

Customer writes use a fixed PUT route on the local payment simulator.
The tenant, partition, customer ID and integer Unix timestamp identify a
version. Send a later timestamp to correct a name. A lost reply triggers
read-back verification. Payment operations stay read-only.

### Check import progress

Each import step processes **one page per execution**. Submit another run
or use a [schedule](#schedule-a-workflow) with the same event. A page holds
1–50 rows (default 25). Keep the default schedule overlap policy to avoid
competing for a checkpoint. Admins can use the usual organization headers
with these endpoints.

- `GET /api/v1/workflows/{id}/checkpoints/sync_customers?source=sync_customers&partition=north`
  returns the revision, watermark, update time and `has_more` after the first
  successful page. Use the actual step ID and operation type for other drafts.
  A false value means the scan ended. The next run starts a new scan.
- `GET /api/v1/workflows/{id}/quarantine` lists invalid rows by source
  position and reason, omitting payloads. Use `limit` (1–100) and the last
  row's UUID as `after`. Repeated scans deduplicate entries. Quarantine
  requires operator review and does not automatically repair records.

The worker orders rows by timestamp and ID. REST scans freeze the highest
change sequence. SFTP scans cap the modification time and require immutable
files retained through the scan. The directory limit is 512 entries and 100
matching files. Keep source IDs and step IDs stable across versions. Use a
new step ID to start a new checkpoint when changing the underlying dataset.

At the next scan, the worker rereads from the highest processed timestamp
minus `overlap_seconds` (0–86400, default 300), including ties. Larger windows
catch later arrivals at the cost of rereading more pages. Deletes and arrivals
older than the window require separate reconciliation.

PostgreSQL verifies and commits the target rows first. The platform then
saves quarantine entries, checkpoint and step result together. A crash in
between can repeat the merge. Newer customers cannot be overwritten by older
versions, and conflicting shipment contents fail the transaction. A malformed
source position or an inconsistent page stops progress. A concurrent worker
with a stale revision fails with `checkpoint_changed`.

## Sync customer reports to SQL Server

The optional `reporting` profile runs SQL Server 2022 Developer on the
internal Docker network. Use an x86-64 Docker host for this demo. The
platform and accounting databases stay on PostgreSQL. Review the
[SQL Server Linux license](https://go.microsoft.com/fwlink/?LinkId=746388)
before starting. If you accept the license, run the following from the
repository root.

```sh
ACCEPT_EULA=Y sh scripts/start-reporting.sh
docker compose up -d --build --wait api external-postgres
docker compose exec -T external-postgres psql -U accounting_owner -d accounting -v ON_ERROR_STOP=1 < simulators/imports.sql
docker compose up -d --build worker
```

Start with [customer synchronization](#import-customers-and-shipments)
to populate `accounting.customers` in the external PostgreSQL database.
The setup SQL above also adds the paging index to existing volumes.

1. As North Store's admin, send `POST /api/v1/connections` with
   `{"name":"Reports","protocol":"sqlserver","target":"reporting","secret_ref":"reports"}`.
   Verify the read-only probe with `POST /api/v1/connections/{id}/test`.
2. Save and publish [the reporting draft](examples/report-customers.json).
   Use the ledger connection for `1111…`, the reporting connection for
   `2222…` and their respective revision numbers. Submit `{"partition":"north"}`.
   The step copies up to 50 customers per execution. Check
   `GET /api/v1/workflows/{id}/checkpoints/report_customers?source=report_customers&partition=north`
   and repeat with a fresh submission key while `has_more` is true.
3. Publish [the lookup draft](examples/report-lookup.json) with the reporting
   connection. Submit `{"partition":"north","customer_id":"c1"}`. The step reads
   one customer and exposes the row to subsequent workflow steps. For an
   offline preview supply a `report_lookup` fixture with `partition`,
   `customer_id`, `updated_at` and `name`. Execution history omits the row.

The report is a current-state copy. Each scan fixes an upper timestamp
and reads pages ordered by timestamp and case-sensitive customer ID.
A customer updated beyond the ceiling moves to the next scan. The same
[overlap and quarantine rules](#check-import-progress) apply. The sync
does not copy deletions or preserve intermediate customer versions.

The worker uses up to four ODBC threads per process. It sends a parameterized
batch, inserts missing keys, updates older versions and verifies every row
before committing. A conflicting name at an equal timestamp rolls back
the page. A late commit after a timeout can safely be retried.

The local script keeps the administrator password in the ignored
`.local/reporting-admin` file. Keep it with the `reporting_data` volume.
The API and worker use the restricted `report_writer` login with tenant
filtering. The demo trusts the container's TLS certificate and publishes
no SQL Server host port. The connector is limited to development and test.
Use `docker compose stop reporting` to free memory and the startup script
to restart it.

### Verify reporting

```sh
ACCEPT_EULA=Y sh tests/sqlserver/run.sh
```

This starts the required databases, builds the Linux API image, and runs
the connector, API and worker against a disposable platform database.
Synthetic rows use unique partitions in the partner volumes. The script
leaves the reporting service available. CI runs this suite when
`ACCEPT_SERVICE_BUS_AND_SQL_SERVER_EULAS` is `Y`.

## Reconcile reports and shipment files

Apply the latest migrations using the [Compose setup](#run-with-docker-compose).
Run the reconciliation worker in its own terminal. For recurring checks,
also run the [scheduler](#schedule-a-workflow) in another terminal.

```sh
docker compose run --rm worker python -m integrateiq.workers.reconciliation
```

Add `--once` to process at most one page. Each process handles one page at
a time independently of the integration worker. The platform PostgreSQL
database queues runs and stores their findings. All partner operations
during a check are reads.

### Configure a check

As an admin, send one of the following examples to
`POST /api/v1/reconciliation/rules` with the usual tenant headers. Replace
`workflow_id`, `workflow_version` and `step_id` with the published step to
check. The rule inherits its connection revisions and business keys.

| Rule | Source and comparison |
| --- | --- |
| [Customer reports](examples/reconcile-reports.json) | Use a [reporting step](#sync-customer-reports-to-sql-server). For each PostgreSQL customer in the selected partition, check the SQL Server record by case-sensitive customer ID. Set `compare_name` to false for timestamps only. Names use Unicode NFC normalization. |
| [Shipment files](examples/reconcile-shipments.json) | Use an [SFTP upload step](#deliver-a-shipment-over-sftp). Check each confirmed delivery once against the SHA-256 digest of the actual file bytes at the expected order filename. A matching file proves content at check time. Partner ingestion requires separate evidence. |

Choose a `batch_size` of 1–50. Each run fixes a cutoff at submission time
minus `grace_seconds` (default 300). Customer update times and shipment
confirmations after that cutoff wait for another run. Set the grace period
to zero to check a just-delivered test shipment.

Set `interval_seconds` to 60–31536000 for a recurring rule or null for
manual checks only. Each revision starts its timer from publication. The
scheduler combines missed intervals into one check and skips occurrences
while a run is active. Use `PUT /api/v1/reconciliation/rules/{id}` with
the full definition and an `Expected-Revision` header to revise a rule.
An accepted run keeps its original revision. To pause a rule after a
connection is disabled, change only the interval to null.

### Start a run and read evidence

Admins and operators can start a run. Viewers can inspect rules and results.
Use the following routes under `/api/v1/reconciliation`.

| Request | Result |
| --- | --- |
| `GET /rules` | Current definitions and next due times. Page by `after` using the last rule ID. |
| `GET /rules/{id}?revision=1` | Inspect a specific revision. Omit the query for the current one. |
| `POST /rules/{id}/runs` | Send an `Idempotency-Key` header and no body. Returns 202 and a run ID. Repeating the key returns the same run. A different key during an active scan returns 409. |
| `GET /rules/{id}/runs` | Run history, newest first. Pass the last run ID as `before`. |
| `GET /runs/{run_id}` | Status, checked count, discrepancy count and findings. Pass `next_after` as `after` for the next page. |

Page sizes for API responses use `limit` (1–100, default 50).
A **completed** scan can have findings. A missing target yields `missing`.
Two observed rows for one expected key yield `duplicate`. A report older
than the source by more than `tolerance_seconds` yields `late`. A newer
timestamp outside tolerance, changed name or different file digest yields
`mismatch`. Unreadable evidence yields `unverifiable`. A source scan that
cannot enumerate its expected records fails the run. Findings omit names,
file contents, credentials and raw partner errors.

Each page saves findings and progress together. A worker that loses its
60-second lease cannot commit the page. After three abandoned attempts
on a page the run fails. Every new scan revisits the eligible source keys
to catch changes and deletions at the destination. This costs more reads
than an incremental sync. The scan does not identify target-only keys,
provide a cross-system snapshot or perform repairs.

## Triage incidents

Upgrade PostgreSQL to migration `0019` and restart the API and workers.
Incident collection begins with new terminal failures, exhausted retries,
unknown outcomes and reconciliation findings. Existing history stays as-is.

1. Follow the [dashboard walkthrough](#run-the-execution-dashboard) and run
   a payment check with `pay-002`. Open **Incidents** and select **Payment not paid**.
2. Expand **View evidence** to inspect the current execution timeline.
   An occurrence records the original generation even after a resume.
   Reconciliation occurrences open the specific finding in its scan.
3. As an operator or admin, choose **Acknowledge**, then **Resolve**.
   Both actions are audited. Resolution leaves the underlying work unchanged.
   New evidence reopens a resolved incident. Viewers have read-only access.
4. Submit four more distinct failing checks for that step within ten minutes
   of the first. The same incident should show five occurrences and one alert.

The worker groups by tenant, published workflow version, step, connector,
category and an allowlisted error code. It saves each execution generation
or numbered finding once, in the transaction that records the result.
Concurrent writers serialize on the matching incident. This avoids a second
queue and costs extra database work on failures. A later scan observing the
same discrepancy creates new evidence. Redelivering the original page adds none.

### Incident API

Use the usual organization and bearer headers under `/api/v1`.

| Request | Purpose |
| --- | --- |
| `GET /incidents` | Filter by `workflow_id`, `status` or `alerted=true`. Use the last ID as `after`. |
| `GET /incidents/{id}` | Latest evidence first. Pass `next_before` as `before` for older occurrences. Both lists take `limit` from 1 to 100. |
| `GET /executions?incident_id={id}` | Affected executions, including runs that have since been resumed. |
| `POST /incidents/{id}/acknowledge` or `/resolve` | Send `{"expected_revision":1}` using the current revision. A 409 requires reviewing the latest state. |
| `GET /incidents/alert-policy` | Read the tenant policy. Admins replace it with `PUT` on the same path. |

The default policy is `{"threshold":5,"window_seconds":600,"cooldown_seconds":900}`.
New evidence triggers at most one in-app alert per group per transaction
when the rolling count reaches the threshold and cooldown has elapsed.
Acknowledging or resolving preserves the cooldown. Each alert retains the
policy used at the time. This works without AI or external notification services.

### Operational metrics

`GET /api/v1/metrics/summary?hours=24` accepts 1–168 hours. Execution counts,
retries and end-to-end latency cover executions accepted in the window.
Success rate divides successes by successes plus failures and unknown outcomes.
It is null when none qualify. Latencies use recorded completion times only.
Connector p50 and p95 measure completed attempts started in the window,
including local processing time and excluding interrupted attempts and reused
proofs. Batch times use the destination connector. Discrepancies count findings
from scans started in the window. Alerts use their creation time.

Unresolved incidents, expired leases and backlog are current snapshots.
Queue depth counts pending or retrying executions whose current dispatch
is due. Lag measures the oldest due dispatch. Reconciliation lag measures
the age of the oldest unfinished scan. Both lags are in seconds.

## Diagnose an incident

Apply migration `0019`. The API and diagnostic worker need the same settings.
The normal integration worker, incident reporting and reconciliation operate
independently. With local authentication already configured, run the following
from the repository root for an offline demonstration.

```sh
AI_BACKEND=fixture docker compose up -d --build api diagnostics
```

1. In North Store as `demo-alex`, open **Documents**. Approve the title and
   text in [the synthetic ERP guide](examples/contract-guide.json). Use only
   reviewed plain text cleared for provider use. The API rejects several common
   secret and email patterns. This check cannot identify all sensitive data.
2. As an operator or admin, open **Incidents**, select a failure and choose
   **Request diagnosis**. The dashboard polls while pending. Inspect the
   hypothesis, confidence, next review step and sources. Weak or conflicting
   evidence produces **Insufficient evidence**. The fixture uses deterministic
   rules and consumes zero model tokens.
3. Replace or revoke the guide. The old text leaves the local search index
   immediately. Refreshing the incident hides the prior diagnosis. Request a
   fresh review against the current references.

Use the standard bearer and organization headers for these API routes.

| Route under `/api/v1` | Behavior |
| --- | --- |
| `GET /documents` | Operators and admins list active versions with `after` and `limit`. |
| `GET /documents/search?q=contract` | Search approved PostgreSQL passages, up to four matches. |
| `POST /documents` | Admins submit `title`, `content` and `approved: true`. Maximum 24,576 characters in 768-character sections. |
| `PUT /documents/{id}` | Replace the full text with approval and `expected_version`. Retain historical version metadata and the content digest. |
| `DELETE /documents/{id}?expected_version=1` | Revoke a version. Membership changes and document actions are audited. |
| `POST /incidents/{id}/diagnose` | Operators and admins submit `{"expected_revision":1}`. Returns 202 with the new or existing job. Disabled diagnosis returns 503. |
| `GET /incidents/{id}/diagnosis` | Read the current status, citations, prompt version, deployment, elapsed milliseconds and token count. |

The dedicated PostgreSQL queue deduplicates by incident revision, document
corpus and provider configuration. Any document change invalidates all prior
diagnoses for the organization. This favors simple revocation at the cost of
extra requests for unrelated incidents. Admission allows ten new requests per
organization per minute. Only one job per organization can run at once. The
worker rechecks permissions and evidence before inference and publication.
A lost lease or provider failure requires an explicit new request.

The worker sends normalized incident and attempt metadata, change counts,
bounded historical observations and approved excerpts. It excludes raw
events, customer identifiers, logs, credential references and mapping values.
The model selects a category, qualitative confidence and evidence IDs. The
server validates citations against the retrieved set and supplies fixed
review guidance. No model text can dispatch a workflow or authorize a change.
A 15-second inference budget, 8 KiB evidence limit, one chat call and
512 completion tokens bound each request. An optional search embedding adds
one extra call. Indexing uses a separate worker and has separate provider costs.

### Ask the assistant

Open **Assistant** as an operator or admin. Select a recent incident and
ask why it failed. For a hypothesis, first request a diagnosis in **Incidents**.
Ask which runs were affected, then choose **Use for timeline** and send the
follow-up. Each response shows the observed evidence and source IDs separately
from any hypothesis or review advice. Previous answers are snapshots. Recheck
the incident before acting. The fixture uses keyword routing.

The API accepts the same tenant and bearer headers as diagnosis.

1. `POST /api/v1/assistant/conversations` creates a private conversation.
2. `POST /api/v1/assistant/conversations/{id}/messages` accepts a question,
   the returned revision and optional filters. For example, send
   `{"question":"Which runs failed?","expected_revision":0,"scope":{"day":"2026-12-18"}}`.
   Omit `scope` to reuse the last successful filters or send `{}` to clear them.
3. `GET /api/v1/assistant/conversations/{id}` returns snapshots and the latest
   revision to the owner in that organization. Refresh after an error.
   A failed provider request consumes an attempt.

| Question | Scope and result limit |
| --- | --- |
| Why did this incident fail? What should I verify before replay? | `incident_id` for observations and the current diagnosis when available |
| Which runs failed? | Optional `workflow_id`, `incident_id` and UTC creation `day`, latest 10 failures |
| Show the execution timeline | `execution_id`, first 12 facts with a link to the full execution |
| Compare versions | `workflow_id`, `base` and `target` for published step, mapping, schema and configuration change counts |
| Search documents for ERP | Up to four active PostgreSQL excerpts. Treat document contents as untrusted text. |
| Show reconciliation findings | `run_id`, first 10 finding types and IDs without record keys |

Azure OpenAI requires inference access for the API identity. Only the current
question goes to the intent classifier. Keep secrets, personal data and raw
events out of questions. The server validates IDs separately and rechecks
permissions before the lookup. Each turn permits one lookup, up to 320
question characters, 128 completion tokens, 16 KiB of answer data and a
15-second processing timeout. A tenant can start five conversations per
minute with ten attempts each. Conversation data stays in PostgreSQL for
`ASSISTANT_RETENTION_HOURS` (default 24, range 1–720). Expiry blocks reads
immediately. The diagnostics worker removes expired rows in batches of 100.
Run `python -m integrateiq.workers.diagnostics --once` for one cleanup batch
even when AI is disabled. Reference changes hide earlier incident and
document answers. Stored snapshots remain until cleanup.

### Switch AI providers

The API classifies assistant questions and the diagnostics worker assesses
incidents. Both use the same `AI_BACKEND`. Configure each provider once,
then change that selector and restart both processes. This is a deployment
setting shared by all tenants. Users cannot choose an endpoint in a request.

| `AI_BACKEND` | Settings for the selected profile |
| --- | --- |
| `disabled` | Default. Workflows run independently. |
| `fixture` | Offline rules for development and tests. |
| `ollama` | Set `AI_OLLAMA_MODEL` to an installed local model tag. Development and tests only. |
| `gemini` | Set `AI_GEMINI_MODEL` and `AI_GEMINI_API_KEY`. |
| `openai` | Set `AI_OPENAI_MODEL` and `AI_OPENAI_API_KEY`. |
| `azure` | Set `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_CHAT_DEPLOYMENT`. Requires managed identity. |

Use an ignored local `.env` or inject secrets through the deployment environment.
Choose a model supporting strict JSON Schema output, completion limits and
token usage. See the [Gemini](https://ai.google.dev/gemini-api/docs/openai)
and [Ollama](https://docs.ollama.com/api/openai-compatibility) compatibility
references. For the [Gemini unpaid tier](https://ai.google.dev/gemini-api/terms),
use only synthetic demo data. Check the provider's terms before sending
operator questions or approved documentation.

For example, with `AI_OLLAMA_MODEL` already set, switch a local Compose
installation to Ollama, then return to the offline fixture when finished.

```sh
AI_BACKEND=ollama docker compose up -d --build api diagnostics
AI_BACKEND=fixture docker compose up -d api diagnostics
```

Host Python uses `127.0.0.1:11434`. Compose uses
`host.docker.internal:11434` and needs a reachable host service. Keep the
model server private. Use host Python if the server only accepts loopback.
Cloud requests can incur charges. There is no automatic fallback to a
different provider. Changing the model or provider isolates earlier diagnoses
and makes pending jobs stale. Request a fresh diagnosis after switching.
Rotating a key alone preserves existing diagnoses.

Keep `RETRIEVAL_BACKEND=postgres` for built-in search with any model.
[Azure hybrid retrieval](#optional-azure-adapters) is independently selectable
for live models and sends document text to Azure for indexing. The checked-in
Terraform AI option still provisions Azure OpenAI and Azure AI Search together.

To add a provider, define its validated settings and target in
[config.py](src/integrateiq/core/config.py). Reuse the Chat Completions
adapter or implement [Chat.complete](src/integrateiq/modules/assistant/chat.py)
and register it in `resolve`. Update Compose, the evaluation CLI and
[provider tests](tests/unit/test_diagnosis.py). The application owns
authorization, evidence selection, citation checks and approval.

### Evaluate diagnosis

Run `uv run --locked python -m integrateiq.modules.assistant.evaluate` for the
offline synthetic checks. The local run matched all 10 labels for both the
fixture and deterministic baseline. All 10 citation sets were valid, all
10 included the required facts, and all nine actionable cases contained the
expected review cue. The unknown case abstained and the malicious reference
failed to redirect the diagnosis. Total fixture time was 1.31 ms with zero
model tokens and zero inference cost. These are contract checks using the
same classifier on both sides. PostgreSQL integration tests separately
verify tenant isolation and access after revocation.

For a live check, explicitly append `--provider ollama`, `--provider gemini`,
`--provider openai` or `--provider azure`. The name must match `AI_BACKEND`.
The existing `--azure` flag still works. This sends ten synthetic cases to
the configured model and may incur charges. Without a flag the evaluation
always uses offline fixtures. Inspect `failed_cases`, citation counts and
accuracy. Live cost is reported as unknown.

### Optional Azure adapters

For an authorized environment use `AI_BACKEND=azure`, set
`AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com` and supply
`AZURE_OPENAI_CHAT_DEPLOYMENT` for a deployment supporting
[structured outputs](https://learn.microsoft.com/en-us/azure/ai-foundry/openai/how-to/structured-outputs?view=foundry-classic).
Run `python -m integrateiq.workers.diagnostics` with a managed identity
authorized for inference. Local Compose uses the offline profile.

For [hybrid retrieval](https://learn.microsoft.com/en-us/azure/search/hybrid-search-how-to-query)
set `RETRIEVAL_BACKEND=azure`, `AZURE_OPENAI_EMBEDDING_DEPLOYMENT`,
`AZURE_SEARCH_ENDPOINT=https://<resource>.search.windows.net` and
`AZURE_SEARCH_INDEX`. Use a dedicated index with a string key named `key`,
a filterable string `tenant`, searchable string `content` and a searchable
float collection `vector` matching the embedding dimensions. Run one separate
`python -m integrateiq.workers.diagnostics --index` process with index write
access. The diagnosis process needs read access. The indexer upserts versioned
sections and removes retired ones asynchronously. Remote search ranks keys
under a tenant filter. PostgreSQL verifies the active version and supplies
the text. New text becomes available remotely after indexing. Each command
supports `--once` for a single poll.

## Approve a repair or correction

Apply migration `0019` and restart the API and execution workers together.
In **Incidents**, expand **View evidence** on an open or acknowledged
occurrence. An operator or admin can preview and request a plan. An admin
reviews the version, carried steps and possible writes, then confirms
**Approve plan** and **Apply and queue** separately. One admin can perform
both actions. Check the resulting execution and verify the destination
before resolving the incident. Each transition records the actor and time.

If the latest occurrence has a completed diagnosis, select **Attach the
current diagnosis and its sources** to cite it. The server derives the
category and evidence IDs from the current report. It rechecks the report
at approval and dispatch. Changing the references invalidates cited plans.
Replace a stale request to create a new plan with separate approval. Prior
plans remain in history as superseded. Applied plans cannot be replaced.

### Correct a failed mapping

For a local example, publish the [order workflow](#create-a-purchase-order-through-soap)
with the `CustomerName` source set to `event.customer.absent`. Submit a new
order using the original example event. Payment verification succeeds,
then mapping fails before the SOAP call. Restore `event.customer.name`,
save the next draft and publish it. Request a correction from the original
incident. The preview should carry `verify_payment` and start at
`create_purchase_order`. The linked execution sends the order once.

A preview uses the original event and verified outputs. Provide JSON fixtures
keyed by step ID for remaining reads, as in a workflow dry run. Fixtures are
never executed or stored in the proposal. The worker performs real reads.
A successful preview checks mapping and contracts and cannot predict partner
availability.

Corrections require the latest published version of the same workflow,
an unchanged trigger, matching ordered step IDs and operations, an identical
successful prefix with saved outputs and a changed failed step. The original
execution and attempts remain available. Skipped prefixes, batch steps,
uncertain outcomes and failed writes with existing attempts require separate
review. A mapping correction cannot add support for a new SOAP contract.

### Repair one finding

Use the latest completed scan with the current rule and published version.
Start a fresh scan for older reports without row fingerprints.

- For a missing, late or mismatched report row, the worker checks the
  PostgreSQL source fingerprint again and compares the SQL Server destination
  under a key-range lock. It verifies the write before committing. A changed
  source, changed target or newer destination blocks replacement. An already
  matching destination needs no write. Source and target checks use separate
  transactions, so run reconciliation again to detect later drift.
- For a missing shipment the worker reconstructs the CSV from saved evidence,
  checks the approved digest and publishes without overwriting. After a lost
  reply or lease it only verifies the remote file. A changed file, duplicate
  record or unverifiable finding requires manual investigation.

Repairs use the normal outbox and execution worker. They leave import
checkpoints unchanged. An applied proposal cannot be queued twice, and a
repair cannot be replayed as an ordinary workflow. For another repair,
reconcile again and review the new evidence.

### Proposal API

Use the normal tenant headers. Each proposal binds the incident revision,
occurrence, published target and plan. A change to the incident, source
execution or published target can invalidate approval. After HTTP 409,
refresh the evidence and review the plan again.

| Request under `/api/v1` | Body or result |
| --- | --- |
| `POST /proposals` | Send `incident_id`, `occurrence`, the incident's `expected_revision` and optional `fixtures` for remaining reads. Optionally supply `diagnosis_id` for citations and `replaces` with the current proposal ID to replace the request. Returns a validated plan at revision 1 without partner writes. |
| `GET /proposals?incident_id={id}&occurrence=1` | Latest 20 plans for that occurrence, newest first. |
| `POST /proposals/{id}/approve` | Send `{"expected_revision":1}`. Approval moves the proposal to revision 2. |
| `POST /proposals/{id}/apply` | Send `{"expected_revision":2}`. HTTP 202 includes the queued `execution_id`. Track it under `GET /executions/{id}`. |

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

## Run the worker

After migrating PostgreSQL, run the worker alongside the API. Compose mounts
the API's input volume read-only in the worker for events over 64 KiB.
For host Python, use the same storage path, allowed REST and SOAP origins and connection
credentials as the API. The worker needs no webhook secrets or user tokens.

```sh
docker compose up -d --build --wait payment-rest
docker compose up -d --build worker
docker compose logs worker
```

For host Python use `uv run --locked python -m integrateiq.workers`.
Each poll publishes at most one due message and consumes at most one delivery.
To run a single sweep and poll in Compose, stop the continuous worker first.

```sh
docker compose stop worker
docker compose run --rm worker python -m integrateiq.workers --once
```

### Verify a payment and inspect the result

With the continuous worker running, [submit the manual example](#manual-run).
Set `EXECUTION_ID` to the returned `execution_id`. The example should reach
`succeeded`. Repeat with `pay-002` and a new idempotency key to see a
`failed` execution with `payment_not_paid`, even though the HTTP request succeeded.

```sh
curl --fail "http://127.0.0.1:8000/api/v1/executions?limit=10" \
  -H "Authorization: Bearer demo-sam" \
  -H "X-Organization-ID: $ORGANIZATION_ID"
curl --fail "http://127.0.0.1:8000/api/v1/executions/$EXECUTION_ID" \
  -H "Authorization: Bearer demo-sam" \
  -H "X-Organization-ID: $ORGANIZATION_ID"
```

Members can list their organization's runs newest first. Filter by `workflow_id`,
`status`, inclusive `created_from` or exclusive `created_before`. Use timestamps
with a time zone. Pass the last execution ID as `after` for the next page
(`limit` defaults to 50 and accepts 1–100). The detail route includes the
correlation ID, steps, attempt times, HTTP statuses, error codes and trace IDs.
The UUID without hyphens matches the trace ID in the outbound `traceparent`.
Inputs, step outputs, raw responses and credentials stay out of both routes.

- Previews and live reads require the original payment ID, a paid status,
  the exact integer amount in minor units and the original currency, even
  when the workflow omits custom assertions.
- The worker checks the pinned connection revision and current enabled state
  before each read. It rejects redirects and limits the response to 16 KiB.
  Timeouts, network failures and HTTP 408, 429, 500, 502, 503 and 504 can
  retry within the per-step budget. A valid `Retry-After` sets a minimum delay.
- Each dispatch handles one step. This adds a queue round trip per subsequent
  step, but recovery can reuse completed outputs. The worker saves each attempt
  before the request. Interrupted reads count toward the step's attempt limit.
  The outcome commits with the next dispatch, if any.

### Inspect local delivery

After a manual run, check the queue using the local development database.
The following query shows only references and delivery metadata.

```sh
docker compose exec -T postgres psql -U integrateiq -d integrateiq <<'SQL'
SELECT o.organization_id, o.execution_id, o.generation, o.attempts,
       o.published_at, j.message_id, j.delivery_count, j.dead_letter_reason
FROM outbox o
LEFT JOIN local_jobs j
  ON (j.organization_id, j.message_id) = (o.organization_id, o.id)
ORDER BY o.due_at DESC LIMIT 10
SQL
```

- Each poll claims one due outbox row for 30 seconds, commits the claim,
  sends the reference with a 20-second timeout, then confirms publication.
  Idle polls wait one second. Concurrent publishers skip locked rows.
- Delivery is at least once. If publication is interrupted, another poll
  can reclaim the row after expiry. A resend uses the same message ID.
  The local broker retains settled rows so a resend cannot reopen a job.
- The broker offers renewable 30-second delivery leases. An unacknowledged
  job becomes available again on expiry. Expired tokens cannot settle work.
  The next receive after ten expired deliveries moves the job to dead letter.
  Delivery counts are independent of publication attempts and workflow retries.

## Service Bus delivery

Both adapters use the same publisher and execution consumer. Service Bus
messages carry organization, execution and message IDs, generation, message
type and due time. The transport ID combines the organization and message
IDs. The consumer checks the dispatch in PostgreSQL even when the queue
delivers the same ID twice. Invalid envelopes go to the dead-letter queue.
The adapter receives one message at a time in
[peek-lock mode](https://learn.microsoft.com/en-us/azure/service-bus-messaging/message-transfers-locks-settlement)
and renews or settles it on the original receiver.

Use one transport per environment. Switching transports leaves previously
published jobs on their original queue. The regular Compose worker uses
PostgreSQL. The emulator is a separate development and test environment.

### Test both adapters locally

Review the [Service Bus emulator license](https://github.com/Azure/azure-service-bus-emulator-installer/blob/main/EMULATOR_EULA.txt)
and [SQL Server Linux license](https://go.microsoft.com/fwlink/?LinkId=746388).
As described in [Microsoft's emulator setup guide](https://learn.microsoft.com/en-us/azure/service-bus-messaging/test-locally-with-service-bus-emulator),
`ACCEPT_EULA=Y` accepts both licenses. If you accept both, run the following
from the project root with ports 5672 and 5300 free.

```sh
docker compose up -d --wait postgres
ACCEPT_EULA=Y sh tests/servicebus/run.sh
```

The script generates a disposable SQL password, starts a separate Compose
project, waits for readiness, runs the shared tests and removes its containers
on exit. The emulator uses its own SQL Server instance. The broker tests
keep using PostgreSQL. The emulator's AMQP and health ports bind to loopback.
The tests use a dedicated queue with a five-second lock and duplicate detection
disabled to exercise redelivery and duplicate execution protection.
The optional CI step runs when the repository variable
`ACCEPT_SERVICE_BUS_AND_SQL_SERVER_EULAS` is `Y`.

### Azure configuration

For an existing non-session queue, set `BROKER_BACKEND=service_bus`,
`SERVICE_BUS_NAMESPACE` and `SERVICE_BUS_QUEUE` on the worker. It uses
managed identity. Assign [Azure Service Bus Data Sender and Data Receiver](https://learn.microsoft.com/en-us/azure/service-bus-messaging/service-bus-managed-service-identity)
at queue scope for publishing and consuming respectively. Use a 30-second
lock or longer for the worker's ten-second renewal interval. The local
emulator tests do not verify Azure identity or deployed queue configuration.

## Execution ownership and recovery

PostgreSQL controls which worker can save an execution result. The consumer
checks the organization, execution, outbox message and generation before
claiming the execution. Each successful claim increments a fencing token.
Only a worker with the current owner ID, token, generation and an unexpired
lease can renew or save progress. Handlers run outside database transactions.
The consumer acknowledges delivery after the result commits.

- The execution lease lasts up to 30 seconds. During long operations the
  consumer renews both the delivery and execution leases every 10 seconds.
  Losing a renewal cancels the handler. The execution deadline is one hour
  from the first claim and survives recovery.
- Only an explicitly safe retry creates a delayed continuation. The pinned
  workflow's `retry_policy` bounds attempts and exponential backoff. Optional
  jitter picks the upper half of the capped delay. A provider's retry delay
  sets a minimum. A retry beyond the deadline fails the run. The retry time
  and next generation's outbox message commit together.
- Every five seconds the worker checks up to 100 eligible rows, skipping
  locked executions. An expired read lease returns to pending with a fresh
  generation. The sweep also repairs missing due retry messages and ends
  runs that have reached their deadline. It leaves unknown outcomes for
  review. Expired writes retain their operation key for verification.
- Migration `0007` preserves pending executions. Downgrading to `0006`
  requires a database where no execution has been claimed, since that
  schema cannot preserve fencing history.

### Recoverable writes

Migration `0009` adds the business effect ledger and links write attempts to
it. The SOAP connector uses the approved origin and order endpoint as its
logical destination. The host and Compose names for the simulator share one
identity. Connection revisions and duplicate registrations of the same origin
share proof. A different HTTPS hostname represents a new destination, so
review the ledger before migrating a partner to a different hostname.

Two events with different submission keys can describe the same order.
PostgreSQL reserves a single operation key for each organization, logical
destination, operation and business key. The reservation stores SHA-256
digests of the business key and intended content. Changing the content under
the same identity fails with `effect_conflict`. Connectors must canonicalize
the business content independently of timestamps, authentication and transport
formatting. The logical destination ID must stay stable across revisions.

| Evidence | Worker action |
| --- | --- |
| First reservation | Commit the intent and attempt before sending. Release database locks before the partner call. |
| Previously confirmed result | Reuse its reference without sending again. |
| Proven unsent request | Schedule a bounded retry on the original execution with the same key. A separate event cannot bypass its backoff. |
| SFTP access denied before rename | Stop with `write_access_denied` if attempts remain. Restore access and authorize resume on the original execution. A separate event or linked replay cannot take over the reservation. |
| Definitive refusal or exhausted write budget | Stop further sends for that reservation. |
| Lost response or expired write lease | Dispatch verification only. A matching business key, content and nonempty destination reference establish success. |
| Missing, conflicting or inconclusive evidence | Stop with `outcome_unknown` and block downstream work. An interrupted verification also stops for review. |

The attempt timeline distinguishes reads, writes, verification, reuse and
batch imports. Batch imports use the repeatable merge described above.
The timeline masks opaque ERP and ledger references to their last six characters.
Operation keys, file digests, raw content and full receipts remain private.
Saving the proof, checkpoint and next dispatch uses one fenced transaction.
Verification has a separate opportunity even when the last write used the
entire attempt budget. This conservative policy can leave an execution for
review if a concurrent lookup happens before the destination exposes its
record. External guarantees still depend on the partner's idempotency and
lookup semantics. Downgrading to `0008` is blocked once the ledger has records.

Run the focused tests with the local Compose PostgreSQL service running.

```sh
uv run --locked pytest tests/integration/test_effects.py
```

### Cancel, resume or replay an execution

Apply migration `0010` before starting the updated API and workers. It uses
PostgreSQL 15 or later to keep exactly one original run per trigger receipt
and deduplicate linked replay requests. Downgrading is blocked once the
database has cancellation or linked replay history.

Use your organization's bearer token and `X-Organization-ID` as above. The
dashboard shows cancellation, partial failure and replay links. Submit
recovery commands through the API. These paths start at
`/api/v1/executions/{execution_id}`.

| Request | Access | Result |
| --- | --- | --- |
| `POST /cancel` with no body | Operator or admin | Returns 202 with the current run. Repeating a cancellation is safe. |
| `GET /replay-preview?mode=resume&target_version=1` | Operator or admin | Shows the first step to run, expected generation and possible writes with their connection pins. Use `mode=replay` to review a full restart. |
| `POST /replay` | Admin with `recovery:execute` | Rechecks the review, records the decision and queues the work in one transaction. Returns 202 with the execution summary. |

**Cancellation** stops pending and delayed work immediately. A running worker
checks for cancellation while saving each attempt intent. An operation whose
intent has already committed can complete. The worker records its evidence
and stops before the next step. Cancellation cannot reverse a write. If an
unconfirmed write remains, the run retains `outcome_unknown` and its operation
key. A cancelled, proven-unsent retry closes its reservation to further sends.

**Resume** uses the failed execution's ID and pinned version. It keeps successful
and skipped steps, attempt counts and the original deadline. Use this after
a recoverable failure such as a pending payment or disabled connection.
Restore access first. Submit the version and generation from a fresh preview.
List every possible remaining write by step ID in preview order, including
conditional writes. For example, a payment-only retry could use this body.

```json
{"mode":"resume","target_version":1,"expected_generation":1,"approved_writes":[]}
```

**Replay** starts a linked execution from the first step. A failed run can
replay its pinned version. Switching a failed run to a newer version requires
an [approved correction](#approve-a-repair-or-correction). A cancelled or
successful run can replay on the same or a newer published version of the
same workflow. Full replay uses the original input,
rechecks the trigger and source schemas and reruns reads. It carries no
step outputs across versions. The business ledger reuses matching confirmed
orders and rejects conflicting content. A replay cannot redirect a confirmed
order to a new ERP destination. Review every possible write before approving
a restart. Supply a fresh request UUID and reuse it for retries of that request.

```json
{
  "mode": "replay",
  "target_version": 2,
  "expected_generation": 3,
  "approved_writes": ["create_purchase_order"],
  "request_id": "5367bc57-4321-4766-aa23-f09698d0fe72"
}
```

A 409 means the run or request is ineligible. Refresh the timeline and
review the current version, generation, live connections and write list.
Active or unresolved runs sharing the input receipt block new recovery.
A source with a linked replay cannot also resume. Unknown outcomes require
separate verification or resolution. The API provides no force override.
A failed run with a previously confirmed write has `partially_failed: true`
in its timeline. Original trigger retries always return the original run.

## Verify changes

With the Compose database running and migrations applied, run the Python
checks below. CI also runs the container build and smoke test above.

```sh
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked pyright
uv run --locked alembic check
uv run --locked pytest
```

Integration tests create a disposable database on the local Compose service,
exercise migrations and constraints, then remove that database. They ignore
the application's `DATABASE_URL`. Run `uv run --locked pytest -m "not integration"`
for the checks that work without Docker.

The standalone SFTP tests use disposable keys and a loopback server. To also
exercise manual workflows and both signed order scenarios, run

```sh
docker compose up -d --build --wait payment-rest erp-soap external-postgres logistics-sftp
TEST_IMPORTS=1 TEST_ORDER_DEMO=1 TEST_ACCOUNTING_SIMULATOR=1 TEST_PAYMENT_SIMULATOR=1 TEST_ERP_SIMULATOR=1 uv run --locked pytest
```

### Frontend and browser checks

Run these commands from the repository root with the Compose PostgreSQL
and payment simulator services running. On Linux CI the browser install
also uses `--with-deps` for system libraries.

```sh
cd frontend
npm ci
npm run lint
npm test
npm run build
npx playwright install chromium --only-shell
cd ..
TEST_DASHBOARD=1 uv run --locked pytest tests/integration/test_dashboard.py
```

The pytest fixture starts an isolated API and worker with a disposable
database and a published manual workflow. Playwright starts Vite on loopback
port 15173. Browser screenshots are written to the ignored
`frontend/test-results/` directory. The test uses synthetic credentials.

## Database design

Local development and CI use PostgreSQL 18. Azure Database for PostgreSQL
Flexible Server is configured in Terraform with the same migration history.
External PostgreSQL and SQL Server reporting use separate credentials.

A user is identified by issuer and subject. Each organization assigns that user
one role through a membership. Tenant-owned records that reference a member
should use the composite foreign key `(organization_id, user_id)`.
