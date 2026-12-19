# Architecture

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

IntegrateIQ uses a modular Python backend with separate API and worker processes. The browser talks to FastAPI. PostgreSQL records the work and its outcome, even when a partner times out or a worker restarts.

## How a workflow runs

1. **Accept the event.** FastAPI accepts a manual request, signed webhook or
   scheduled run. PostgreSQL saves the execution and the work to dispatch
   in one transaction. A duplicate webhook returns the original execution.
2. **Run the published version.** A worker picks up the job through the
   local PostgreSQL queue or Azure Service Bus. For the order example it
   verifies payment over REST, creates a SOAP purchase order, records the
   ledger entry in PostgreSQL and publishes a shipment CSV over SFTP.
3. **Verify the outcome.** The worker records attempts, external references
   and errors. It retries eligible transient failures with backoff. When
   delivery cannot be confirmed, operators see the uncertainty before
   deciding whether to resume, replay or repair.

For immediate read operations, the [synchronous gateway](workflow-engine.md#call-a-published-gateway)
runs a registered operation inline. The API, workers and scheduler share
one Python codebase and one migration history across local and Azure deployments.

## Database design

Local development and CI use PostgreSQL 18. Azure Database for PostgreSQL
Flexible Server is configured in Terraform with the same migration history.
External PostgreSQL and SQL Server reporting use separate credentials.

A user is identified by issuer and subject. Each organization assigns that user
one role through a membership. Tenant-owned records that reference a member
should use the composite foreign key `(organization_id, user_id)`.

## Components and boundaries

```mermaid
flowchart TD
  UI[React console] --> API[FastAPI]
  Events[Signed webhooks and scheduled triggers] --> API
  API --> DB[(PostgreSQL)]
  DB -->|Due outbox records| Publisher[Publisher]
  Publisher --> Queue[PostgreSQL queue or Azure Service Bus]
  Queue --> Worker[Execution worker]
  Worker --> Partners[REST, SOAP, SFTP and SQL systems]
  Worker -->|Attempts, checkpoints and evidence| DB
  Partners --> Reconcile[Reconciliation worker]
  Reconcile -->|Discrepancies| DB
  DB -->|Approved references and incident evidence| Diagnose[Diagnostics worker]
  Diagnose --> Model[Selected AI provider]
  Diagnose -->|Validated citations| DB
```

| Component | Responsibility |
| --- | --- |
| [React console](../frontend/src/main.tsx) | Select an organization, publish workflows and inspect or authorize operational actions. |
| [FastAPI](../src/integrateiq/main.py) | Authenticate, authorize, validate and record submissions. Serve the built console in the release image. |
| [Execution service](../src/integrateiq/modules/executions/) | Own transitions, retry decisions, attempt evidence and confirmed business effects. |
| [Connectors](../src/integrateiq/connectors/) | Translate registered operations into bounded protocol requests. |
| [Workers](../src/integrateiq/workers/) | Publish and consume jobs, run schedules, reconcile destinations and process diagnostics. |
| [Assistant](../src/integrateiq/modules/assistant/) | Retrieve approved evidence, select read-only lookups, validate provider output and retain scoped answers. |

Local runs store payloads on disk. The managed deployment uses Blob Storage,
Key Vault and managed identity. PostgreSQL keeps the authoritative execution
state in both environments. [Connector availability](connectors.md) differs
between a deployment and the local partner simulators.

## Design tradeoffs

- **Delivery can repeat.** Saving the execution and outbox row atomically
  protects accepted work. Publication and delivery can still happen twice.
  Generation checks, fenced writes and destination verification limit the
  effects of redelivery. An uncertain external write may require human review.
- **Sequential execution simplifies recovery.** An immutable published
  version determines the remaining steps. A slow partner delays subsequent
  steps, so compare queue age with end-to-end latency in the [benchmarks](benchmarks.md).
- **Separate workers share one database.** Diagnostics and reconciliation
  can run independently of execution. All processes still compete for
  PostgreSQL connections and I/O. Size the connection pool before scaling.
- **Model access is advisory.** AI can classify evidence. Only the
  authorized application routes can approve changes or request a repair.

The [public React walkthrough](../frontend/showcase/) is a separate static
build. It shows recorded data and cannot reach a tenant database or start work.
