# AI diagnostics and assistant

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

The integration worker runs without a model. Enable diagnostics to classify an incident from its recorded evidence, or ask the assistant to run a permitted lookup. [Provider selection](#switch-ai-providers) controls inference independently of document search.

## How AI helps

An operator can [request a diagnosis](#diagnose-an-incident) or
[ask the assistant](#ask-the-assistant) which runs were affected. The service
retrieves relevant evidence and approved documentation for that organization.
The model proposes a cause and cites sources. IntegrateIQ checks the
citations and reports insufficient evidence when the facts do not support
a conclusion. The assistant has read-only access. Operators retain control
over publication, approval and recovery.

AI is disabled by default. The [public demo](https://tosynthegeek.github.io/integrateiq/demo.html)
uses a prepared example and makes no live inference requests.

## Diagnose an incident

Apply migration `0019`. The API and diagnostic worker need the same settings.
The normal integration worker, incident reporting and reconciliation operate
independently. With local authentication already configured, run the following
from the repository root for an offline demonstration.

```sh
AI_BACKEND=fixture docker compose up -d --build api diagnostics
```

1. In North Store as `demo-alex`, open **Documents**. Approve the title and
   text in [the synthetic ERP guide](../examples/contract-guide.json). Use only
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
[config.py](../src/integrateiq/core/config.py). Reuse the Chat Completions
adapter or implement [Chat.complete](../src/integrateiq/modules/assistant/chat.py)
and register it in `resolve`. Update Compose, the evaluation CLI and
[provider tests](../tests/unit/test_diagnosis.py). The application owns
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
