# Workflow engine

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

A workflow combines a trigger and a sequence of steps. Preview the mapping with synthetic inputs, publish an immutable version and select a trigger. The worker records each attempt against the published configuration. See [delivery and recovery](reliability.md#execution-ownership-and-recovery) for failures after dispatch.

## Preview an order mapping in Python

[The order example](../examples/order-mapping.json) describes the data rules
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
   [the payment draft](../examples/payment-workflow.json). Replace the all-zero
   `connection_id` and set `connection_revision` to the revision you reviewed.
   The first save returns draft revision 1.
3. Send `POST /api/v1/workflows/{id}/validate` with `{"expected_revision":1}`.
4. Send `POST /api/v1/workflows/{id}/dry-run` with
   [the event and payment fixture](../examples/payment-preview.json).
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
[payment-schedule.json](../examples/payment-schedule.json). Save, preview
using the matching payment fixture and publish.

The first payment check is due 60 seconds after publication. Start the
[worker](#run-the-worker) and run the scheduler in a separate terminal.

```sh
docker compose run --rm worker python -m integrateiq.workers.scheduler
```

For host Python, use `uv run --locked python -m integrateiq.workers.scheduler`.
Add `--once` to either command for one batch. Continuous mode checks every
five seconds when idle and immediately checks again after a full batch.
The local command talks directly to PostgreSQL. The [Azure timer](../timer/function_app.py) requests a single authenticated batch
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
