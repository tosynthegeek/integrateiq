# Reliability and recovery

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

Start with the execution timeline. A job can fail after an earlier step has already written to a partner. Inspect evidence, reconcile uncertain outcomes and review the proposed writes before authorizing recovery.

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
batch imports. Batch imports use the [repeatable merge](connectors.md#check-import-progress).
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

Use your organization's bearer token and `X-Organization-ID` for each request. The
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

## Reconcile reports and shipment files

Apply the latest migrations using the [Compose setup](development.md#run-with-docker-compose).
Run the reconciliation worker in its own terminal. For recurring checks,
also run the [scheduler](workflow-engine.md#schedule-a-workflow) in another terminal.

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
| [Customer reports](../examples/reconcile-reports.json) | Use a [reporting step](connectors.md#sync-customer-reports-to-sql-server). For each PostgreSQL customer in the selected partition, check the SQL Server record by case-sensitive customer ID. Set `compare_name` to false for timestamps only. Names use Unicode NFC normalization. |
| [Shipment files](../examples/reconcile-shipments.json) | Use an [SFTP upload step](connectors.md#deliver-a-shipment-over-sftp). Check each confirmed delivery once against the SHA-256 digest of the actual file bytes at the expected order filename. A matching file proves content at check time. Partner ingestion requires separate evidence. |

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

1. Follow the [dashboard walkthrough](development.md#run-the-execution-dashboard) and run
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

For a local example, publish the [order workflow](connectors.md#create-a-purchase-order-through-soap)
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
