# Connectors and data imports

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

Follow one order through REST, SOAP, PostgreSQL and SFTP, or start with the batch examples. Use the [local developer setup](development.md#run-with-docker-compose) and [demo identities](security.md#try-local-authentication). All local destination credentials and partner addresses in this guide are for the simulators.

## Try a REST connection

Start the REST simulator and run the payment smoke test after setting
up the [Compose API](development.md#run-with-docker-compose).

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
2. Create a new workflow. Save [the order draft](../examples/order-workflow.json)
   with your payment and ERP connection IDs in place of the zeros and ones.
   Pin the appropriate revision of each connection.
3. Preview with [the order fixture](../examples/order-preview.json). Verify
   that the amount is `125.00` and the customer is `A & B`. Publish revision 1.
4. [Start the worker](workflow-engine.md#run-the-worker) and [submit a manual run](workflow-engine.md#manual-run)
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
[The accounting schema](../simulators/accounting.sql) initializes once on the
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
3. Create a new workflow from the [order draft](../examples/order-workflow.json).
   Append [the accounting step](../examples/accounting-step.json) to
   `definition.steps`. Replace all three connection IDs and pin their revisions.
4. Save and preview with [the order fixture](../examples/order-preview.json).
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
2. Append [the shipment step](../examples/shipment-step.json) after
   `record_accounting` and pin the new connection ID and revision. The ERP
   and ledger references must come from the same order's unconditional writes.
3. Save and preview with [the order fixture](../examples/order-preview.json).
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

## Import customers and shipments

Start the [platform database and API](development.md#run-with-docker-compose) with migration
`0012`. A fresh external PostgreSQL volume initializes both accounting and
import tables. For an existing volume, apply the additive setup once with
the second command below. It is safe to repeat.

```sh
docker compose up -d --build --wait payment-rest external-postgres logistics-sftp
docker compose exec -T external-postgres psql -U accounting_owner -d accounting -v ON_ERROR_STOP=1 < simulators/imports.sql
docker compose up -d --build worker
```

Use the [publication walkthrough](workflow-engine.md#save-preview-and-publish-a-workflow)
to create a separate workflow for each example. Replace the `1111…` ID
with the [REST](#try-a-rest-connection) or [SFTP](#deliver-a-shipment-over-sftp)
connection and `2222…` with the [ledger connection](#record-an-order-in-external-postgresql).
Pin the corresponding revisions. Preview validates the mapping offline.
Submit these events with a fresh idempotency key for each intended run.

| Draft | Manual event | Result |
| --- | --- | --- |
| [Customer PUT](../examples/customer-put.json) | `{"partition":"north","customer_id":"c1","updated_at":1735689600,"name":"Ana"}` | Store one immutable version on the local REST partner. |
| [Sync customers](../examples/sync-customers.json) | `{"partition":"north"}` | Merge the newest version of each customer into `accounting.customers`. |
| [Import shipments](../examples/import-shipments.json) | `{"partition":"PO-"}` | Read [shipment files](#deliver-a-shipment-over-sftp) whose order IDs start with `PO-` and insert them into `accounting.shipments`. |

Customer writes use a fixed PUT route on the local payment simulator.
The tenant, partition, customer ID and integer Unix timestamp identify a
version. Send a later timestamp to correct a name. A lost reply triggers
read-back verification. Payment operations stay read-only.

### Check import progress

Each import step processes **one page per execution**. Submit another run
or use a [schedule](workflow-engine.md#schedule-a-workflow) with the same event. A page holds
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
2. Save and publish [the reporting draft](../examples/report-customers.json).
   Use the ledger connection for `1111…`, the reporting connection for
   `2222…` and their respective revision numbers. Submit `{"partition":"north"}`.
   The step copies up to 50 customers per execution. Check
   `GET /api/v1/workflows/{id}/checkpoints/report_customers?source=report_customers&partition=north`
   and repeat with a fresh submission key while `has_more` is true.
3. Publish [the lookup draft](../examples/report-lookup.json) with the reporting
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
