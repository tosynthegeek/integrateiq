# IntegrateIQ

**An AI-powered integration platform for connecting APIs, databases and file transfers, investigating failures and safely resuming work.**

[Project site](https://tosynthegeek.github.io/integrateiq/) · [Interactive demo](https://tosynthegeek.github.io/integrateiq/demo.html) · [Benchmarks](#performance-benchmarks) · [Quick start](#quick-start) · [Documentation](#documentation)

## Project overview

A store creates a purchase order and records the payment. Then the shipping
partner rejects the file. Retrying the whole order could duplicate work.

IntegrateIQ shows which steps succeeded, what failed and what can safely
run again. In this example, an operator can inspect the delivery evidence
and an administrator can authorize **just the shipment step**. The ERP
order and accounting entry stay intact.

## Dashboard screenshots

![Operations dashboard with six synthetic executions, queue health and two open incidents](docs/screenshots/overview.png)

The dashboard shows six synthetic orders and two open incidents. The diagnosis
uses an offline fixture. [Browse all five views in the demo](https://tosynthegeek.github.io/integrateiq/dashboard.html).

<details>
<summary>View workflow configuration, incident diagnosis, step history and approved recovery</summary>

| Configure and investigate | Review and recover |
| --- | --- |
| [![Four-step workflow editor and dry run](docs/screenshots/workflow.png)](docs/screenshots/workflow.png) **Workflow configuration** · Preview REST, SOAP, PostgreSQL and SFTP steps. | [![ERP diagnosis with four sources](docs/screenshots/diagnosis.png)](docs/screenshots/diagnosis.png) **AI-assisted diagnosis** · Check the incident, failed attempt, earlier success and approved guide. |
| [![Three successful steps followed by an SFTP failure and a proposed resume](docs/screenshots/partial.png)](docs/screenshots/partial.png) **Partial failure** · Review the completed writes and the proposed recovery. | [![Same execution after approval with two shipment attempts](docs/screenshots/recovery.png)](docs/screenshots/recovery.png) **Approved recovery** · Only file delivery needed a second attempt. |

</details>

## Core capabilities

- **Connect systems.** Map data across REST, SOAP, SFTP, PostgreSQL and SQL Server. Test drafts against fixtures before publishing a version.
- **Run durable workflows.** Accept signed webhooks, schedules and manual submissions. Track each attempt, retry eligible failures and verify uncertain writes.
- **Reconcile data.** Resume imports from checkpoints, quarantine invalid records and compare source records with destination files and reports.
- **Diagnose incidents with AI.** Ask which runs were affected and inspect cited evidence. The assistant can recommend a review step. People authorize changes.
- **Separate organizations.** Scope access by membership and role, retain an audit trail and keep credentials out of workflow definitions.

## Architecture

[Explore the interactive architecture diagram](https://tosynthegeek.github.io/integrateiq/architecture.html) to compare the local and Azure deployments.

```mermaid
flowchart LR
  UI[React dashboard] --> API[FastAPI]
  Events[Webhooks and schedules] --> API
  API --> DB[(PostgreSQL)]
  DB -->|Outbox| Q[Local queue or Azure Service Bus]
  Q --> W[Worker]
  W --> Systems[Partner APIs, files and databases]
  W -->|Execution history| DB
  DB -->|Evidence| AI[AI diagnostics]
  AI -->|Cited findings| DB
```

The API records work before acknowledging it. Workers execute the published
version and save progress between steps. [Explore the architecture and tradeoffs](docs/architecture.md).

## Example integration workflow

A signed [order.completed event](examples/order-completed.json) starts a four-step workflow.

| Step | Protocol | What happens |
| --- | --- | --- |
| 1. Verify payment | REST | Match the existing payment to the order amount and currency. |
| 2. Create purchase order | SOAP | Map the order to the ERP contract and retain the order reference. |
| 3. Record accounting | PostgreSQL | Write one ledger entry with the ERP reference. |
| 4. Deliver shipment | SFTP | Publish a CSV with both references and verify its digest. |

If the ERP starts requiring a new field, the workflow stops before accounting
or shipping. The [diagnosis](docs/ai-diagnostics.md) explains the suspected
contract mismatch and points the operator to the evidence.

## Technology stack

| Layer | Technologies |
| --- | --- |
| Dashboard | React, TypeScript, TanStack Query, Vite |
| API and workers | Python 3.14, FastAPI, asyncio, SQLAlchemy, Alembic |
| State and delivery | PostgreSQL 18, Azure Service Bus, Blob Storage |
| AI and retrieval | Azure OpenAI, OpenAI, Gemini or local Ollama · PostgreSQL search or Azure AI Search |
| Deployment and testing | Docker Compose, Terraform, Azure Container Apps, GitHub Actions, pytest, Vitest, Playwright |

## Performance benchmarks

On the same 20-order workload, four worker loops handled **2.17× the throughput**
of one. With 100 orders, the API still acknowledged requests quickly while
the queue grew. Completion time matters alongside webhook latency.

| Orders | Workers | Orders/s | Acknowledgment p95 | Completion p95 | Verified writes | Extra writes |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 20 | 1 | 1.027 | 276 ms | 18.97 s | 60 | 0 |
| 20 | 4 | 2.225 | 278 ms | 8.70 s | 60 | 0 |
| 100 | 4 | 2.263 | 219 ms | 41.51 s | 300 | 0 |

Each row represents one local run with two tenants, four producers, synthetic
partners and AI disabled. The 100-order run included 20 duplicate submissions
and 20 throttled reads. Production performance remains unmeasured.

[Interactive results](https://tosynthegeek.github.io/integrateiq/benchmarks.html) · [Methodology and reproduction](docs/benchmarks.md) · [Raw JSON](benchmarks/local.json)

## Quick start

Preview the public walkthrough locally with Node.js 22.13 or later in the 22.x line.

```sh
git clone https://github.com/tosynthegeek/integrateiq.git
cd integrateiq/frontend
npm ci
npm run build:showcase
npm run preview:showcase
```

Open [localhost:4173](http://127.0.0.1:4173/). For the full API, workers,
database and authenticated dashboard, follow the [development guide](docs/development.md).

## Demo

In the [interactive walkthrough](https://tosynthegeek.github.io/integrateiq/demo.html),
select **ERP schema change** to inspect the sources, then **Shipment recovery**
and **See approved recovery**. Compare the two shipment attempts with the single
ERP write. The public build uses recorded examples and makes no live model calls.

To run the integrations yourself, install Docker Compose and uv, then review
the [local setup and driver license](docs/development.md#run-with-docker-compose).
Run these commands from the repository root.

```sh
sh scripts/order-demo.sh happy
sh scripts/order-demo.sh erp-schema
sh scripts/order-demo.sh sftp-denied
```

## Documentation

| Design and operation | Setup and reference |
| --- | --- |
| [Architecture](docs/architecture.md) | [Development and GitHub Pages](docs/development.md) |
| [Connectors](docs/connectors.md) | [API reference](docs/api-reference.md) |
| [Workflow engine](docs/workflow-engine.md) | [Security and access](docs/security.md) |
| [Reliability and recovery](docs/reliability.md) | [Azure deployment](docs/azure-deployment.md) |
| [AI diagnostics](docs/ai-diagnostics.md) | [Benchmark methodology](docs/benchmarks.md) |
