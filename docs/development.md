# Development and testing

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

Start with [Docker Compose](#run-with-docker-compose) to run the API, or jump to the [signed order demo](#run-the-signed-order-demo) for a disposable end-to-end test. Run shell commands from the repository root unless a step changes directories.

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
| `AI_BACKEND` | Defaults to `disabled`. [Select a provider](ai-diagnostics.md#switch-ai-providers) for diagnosis and assistant questions. |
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

## Run the execution dashboard

Use Node.js 22.13 or later in the 22.x line. For the Compose setup, first
[enable local authentication and seed the demo users](security.md#try-local-authentication).
As `demo-alex` in North Store, [create a payment connection](connectors.md#try-a-rest-connection)
to `http://payment-rest:8080` and [publish the manual example](workflow-engine.md#save-preview-and-publish-a-workflow).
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
   [order-workflow.json](../examples/order-workflow.json) into the draft. Set
   each step's connection ID and revision. Save and validate the draft.
   Use `event` and `fixtures` from [order-preview.json](../examples/order-preview.json)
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
workflow assembled from the [order draft](../examples/order-workflow.json),
[ledger step](../examples/accounting-step.json) and
[shipment step](../examples/shipment-step.json). No running API, worker,
Azure account or personal credentials are required.

Each run assigns fresh IDs to the [order event](../examples/order-completed.json)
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
offline diagnosis fixture against the [approved guide](../examples/contract-guide.json).
It verifies citations to both the failed attempt and the guide. Proposal
creation is blocked and no purchase order, ledger entry or shipment appears.
Recovery requires a compatible contract. For a failure that can be fixed
with a mapping alone, see [correct a failed mapping](reliability.md#correct-a-failed-mapping).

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
The [two-tenant benchmark](benchmarks.md) runs separately.

For all five workflows, review the [two additional Microsoft licenses](reliability.md#test-both-adapters-locally).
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
The [Azure runbook](azure-deployment.md) covers separate deployment and recovery checks.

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
npm run build:showcase
npm run test:showcase
cd ..
TEST_DASHBOARD=1 uv run --locked pytest tests/integration/test_dashboard.py
```

The standalone showcase tests serve the static build on port 4174 under
`/integrateiq/`. They check the order scenarios, gallery, benchmark links
and mobile layout without the API or database.

The pytest fixture starts an isolated API and worker with a disposable
database and a published manual workflow. Playwright starts Vite on loopback
port 15173. Browser screenshots are written to the ignored
`frontend/test-results/` directory. The test uses synthetic credentials.

## Showcase the project

Choose the experience that fits your audience.

| Audience | What they can do | Where to run it |
| --- | --- | --- |
| Anyone with a link | Inspect synthetic orders, follow a diagnosis and compare recovery attempts without signing in | [GitHub Pages walkthrough](#publish-the-walkthrough-on-github-pages) |
| A live presentation | Create workflows, submit orders and investigate incidents against simulators | [Local dashboard](#run-the-execution-dashboard) |
| Invited users | Sign in with Microsoft and use the real API and workers with configured partner systems | [Azure staging](azure-deployment.md#deploy-the-full-application-to-azure) |

### Publish the walkthrough on GitHub Pages

The [showcase](../frontend/showcase/) builds seven HTML pages for the home page,
platform guide, interactive demo, dashboard gallery, architecture diagram,
benchmarks and documentation. It reuses
the dashboard timeline and displays recorded, synthetic executions from the
[three signed order demos](#run-the-signed-order-demo). It needs no API,
database, login, keys or Azure resources.

1. In **Settings → Pages → Build and deployment**, set **Source** to
   **GitHub Actions** once for the repository.
2. Push the [showcase workflow](../.github/workflows/showcase.yml), frontend,
   [screenshots](screenshots/) and [benchmark data](../benchmarks/local.json)
   to `main`. **Actions → Publish showcase** builds the site, tests desktop
   and mobile layouts in Chromium and publishes only `frontend/showcase/dist/`.
3. Open the **github-pages** URL in the successful deployment. Test the
   [walkthrough](https://tosynthegeek.github.io/integrateiq/demo.html) and the
   [benchmark link](https://tosynthegeek.github.io/integrateiq/benchmarks.html)
   before sharing the site on your CV.

Updates to the frontend, screenshots, recorded results, example contract
guide or Pages workflow trigger a new deployment on `main`. To redeploy
manually, open **Actions → Publish showcase → Run workflow** and select
`main`. The deployment runs its own browser checks independently of backend CI.

[GitHub Pages setup](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)
covers repository permissions and publishing sources. Review the public
samples before publishing. Keep real customer records and credentials out
of the static build.

To preview the same build locally, use Node.js 22.13 or later in the 22.x
line and run these commands from the repository root.

```sh
cd frontend
npm ci
npm run build:showcase
npm run preview:showcase
```

Open [the preview](http://127.0.0.1:4173/). Select **Platform** to see how
to configure an integration or **Demo** to inspect a recorded order.
Keys 1–7 open the numbered pages, 8 opens GitHub, 9 opens the local setup
guide and 0 switches between dark and light modes.

In the demo, choose **ERP schema change**,
inspect the two sources, then select **Shipment recovery → See approved
recovery**. Expand the timeline to compare the two shipment attempts with
the single ERP and accounting writes.
