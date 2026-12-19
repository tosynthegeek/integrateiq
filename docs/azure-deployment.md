# Deploy the full application to Azure

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

The dashboard and API share one release image. The [static GitHub Pages walkthrough](development.md#publish-the-walkthrough-on-github-pages) is a separate build. It can be published without Azure.

The default developer workflow remains [local Compose](development.md#run-with-docker-compose). These steps
require a separately authorized Azure environment. The release workflow never
runs Terraform. Deploying the foundation incurs charges even before serving traffic.

## First deployment at a glance

The [release workflow](../.github/workflows/release.yml) builds the React
dashboard and copies it into the [release image](../Dockerfile). FastAPI serves
the dashboard at `/` and the API under `/api/v1/` on the same HTTPS origin.

1. [Prepare the environment](#prepare-an-environment) and
   [bootstrap PostgreSQL](#database-bootstrap) with private network access.
2. [Configure the GitHub environment](#publish-and-release). After CI passes,
   run **Release → publish** on `main`. Use the image digest for
   `bootstrap_digest`, review and apply the migration job plan, then run
   **Release → migrate** on the same commit.
3. Apply the database grants and provision the first organization, Entra user
   and admin membership. Set `serve = true`, review and apply the serving plan.
   Register the resulting URL with a trailing slash as the SPA redirect URI.
   Run **Release → deploy** on the same commit.
4. [Verify readiness](#validate-and-recover), sign-in and organization access
   before inviting viewers. Configure [partner credentials and AI](#partner-credentials-and-ai)
   separately. Local partner simulators and demo tokens stay local.

```sh
url=$(terraform -chdir=infra output -raw api_url)
curl --fail --silent --show-error "$url/health/ready"
printf '\nDashboard %s/\n' "$url"
```

## Validate locally

Use Terraform 1.15.3 and the checked-in AzureRM lock file. From the repository root run

```sh
terraform -chdir=infra fmt -check
terraform -chdir=infra init -backend=false -lockfile=readonly
terraform -chdir=infra validate
terraform -chdir=infra test
uv run --no-project --isolated --python 3.12 --with-requirements timer/requirements.txt python tests/smoke_timer.py
```

The four plan tests use a mock provider. They cover foundation resources, the
manual migration job, core applications and optional AI. After upgrading local
Compose PostgreSQL, `sh tests/check_grants.sh` checks grants with disposable
roles and rolls back. No target subscription or remote state is used by these checks.

After changing the AzureRM version, refresh the lock file for Linux CI and
Intel macOS from the repository root. Include another `-platform` argument
for any additional development platform. Review the signed package results
and commit the updated lock file with the version change.

```sh
terraform -chdir=infra providers lock -platform=linux_amd64 -platform=darwin_amd64
```

## Prepare an environment

1. Choose a unique lowercase prefix of 6–13 characters. Confirm regional support
   and quota for PostgreSQL 18, Container Apps Consumption, Functions Flex
   Consumption and any selected models. Review subnet ranges before peering.
   Register the resource providers used in the plan. Restrict access to the
   deployment principal, including role assignment and storage data access.
2. Configure the two Entra registrations described in the [dashboard setup](security.md#configure-microsoft-entra-sign-in).
   The API needs v2 tokens, the delegated `access_as_user` scope and an application
   ID URI of `api://<api-id>`. The Function requests an application token for
   that resource. Allow the timer identity to obtain it. If assignment is required,
   assign an application role to that identity. The API requires the configured
   tenant, audience, timer client ID and principal object ID and rejects delegated
   tokens for `POST /internal/v1/tick`. The timer has no database role.
3. Use an existing, access-controlled Azure Blob state container outside the
   application resource group. Enable version recovery and separate state keys for
   each environment. Limit access to state and saved plans, which can contain
   sensitive provider attributes. Configure federated credentials or an authorized
   Azure CLI session and set `ARM_SUBSCRIPTION_ID` and `ARM_TENANT_ID`.
4. Copy the variables in [the plan tests](../infra/platform.tftest.hcl) into an ignored
   `infra/staging.tfvars`, omitting the surrounding test block. Replace all example
   identifiers and the budget contact. Use the first day of the current month in
   UTC for the budget start. The 80% alert does not stop spending. Keep
   `bootstrap_digest = null`, `serve = false` and `ai = null` for the first plan.

```sh
terraform -chdir=infra init -reconfigure \
  -backend-config="resource_group_name=$STATE_RG" \
  -backend-config="storage_account_name=$STATE_ACCOUNT" \
  -backend-config="container_name=$STATE_CONTAINER" \
  -backend-config="key=integrateiq/staging.tfstate"
terraform -chdir=infra plan -var-file=staging.tfvars -out=review.tfplan
terraform -chdir=infra show review.tfplan
```

Review cost, replacement actions, access scopes and endpoints. Only after approval
run `terraform -chdir=infra apply review.tfplan`. Repeat the plan and review
cycle at each subsequent infrastructure change. Protect the registry and verify
[managed identity pull requirements](https://learn.microsoft.com/en-us/azure/container-apps/managed-identity-image-pull).
Storage, vault, broker, monitoring and optional AI use service endpoints with
identity controls. Only the database uses private networking here. The API
and timer hosts have public HTTPS endpoints. Review ingress policies and
network restrictions before production.

## Database bootstrap

From a host with VNet connectivity and private DNS, connect using an Entra
database administrator and `sslmode=verify-full`. Use the [managed identity
instructions](https://learn.microsoft.com/en-us/azure/postgresql/security/security-connect-with-managed-identity)
and the names and object IDs from `terraform -chdir=infra output principals`.
In the **postgres** database create one principal for each runtime identity
and the migration identity. Skip the timer. Example with psql variables

```sql
SELECT * FROM pg_catalog.pgaadauth_create_principal_with_oid(
    :'name', :'object_id', 'service', false, false
);
```

In **integrateiq**, grant the migration principal USAGE and CREATE on schema
`public`. Keep runtime identities out of schema ownership and DDL. Ensure
CONNECT on the database and schema USAGE for each intended principal.
The application obtains a fresh token on each new physical connection,
validates the server certificate and limits each process to four pooled
connections plus two overflow connections. Check total capacity before scaling.

## Publish and release

Use protected GitHub environments `staging` and `production`, required reviewers,
a main-only deployment policy and an OIDC trust scoped to the environment.
Set `AZURE_CLIENT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_TENANT_ID` and
`AZURE_PREFIX` as environment variables in GitHub. Grant the release identity
the necessary registry push and tag management, Container Apps and job update,
execution read/start and Function deployment access. Keep resource provisioning
and runtime rights separate.

1. After main CI succeeds, dispatch **Release → publish** for that main SHA.
   It builds the dashboard and one non-root image, scans for fixable critical
   vulnerabilities, pushes a SHA tag and locks the tag. Record the digest.
2. Set `bootstrap_digest` to the published `sha256:...` digest, keep serving off
   and review/apply a fresh plan to create the manual migration job.
3. Dispatch **migrate** on that same SHA. The job runs Alembic upgrade and checks
   model drift. A PostgreSQL advisory lock serializes schema changes. Run
   `psql -v prefix=YOURPREFIX -v ai=false -f infra/grants.sql` against
   **integrateiq** as the object owner or an administrator authorized to grant
   on its behalf. Use `ai=true` when provisioning the two AI roles. Review these
   grants whenever tables or processes change. Provision the first organization,
   Entra issuer/subject user and admin membership through an authorized DBA.
   Never load the local demo identities into a hosted database.
4. Set `serve = true` and review/apply the new plan. Add the resulting API
   origin with trailing slash as a SPA redirect URI. The API serves the built
   dashboard on the same origin. The execution worker handles publication and
   consumption. Reconciliation and diagnostics keep their own PostgreSQL queues.
5. Dispatch **deploy** for the same SHA to run the idempotent migration check,
   roll out each worker and API by digest, check readiness and publish the
   [timer package](../timer) with a remote build. For later application releases,
   use **publish** then **deploy**. Keep the bootstrap digest available for
   recreation and update it to the last verified release. Terraform ignores live
   image changes so configuration updates do not undo a rollout. Use additive
   migrations while the prior application is running. Verify the previous image
   remains compatible before approving a release.

## Partner credentials and AI

Terraform inputs contain no secret values. Configure `origins.rest` and
`origins.soap` with approved HTTPS origins. Under `credentials`, map each
organization UUID and case-sensitive connection reference to `origin` and
`auth_type`. For webhooks map each endpoint UUID to `organization_id` and
`workflow_id` in `webhooks`. Put values directly in Key Vault. Secret names use
the tenant UUID as 32 lowercase hex digits and a lowercase SHA-256 hex suffix.

| Name | UTF-8 input to the suffix hash |
| --- | --- |
| `<tenant>-http-<suffix>` | `<auth_type>:<origin>:<secret_ref>` |
| `<tenant>-hook-<suffix>` | Endpoint UUID as 32 lowercase hex digits |

Rotate by creating a new version of the same secret. Each lookup fetches the
current version. Coordinate webhook signing cutovers with the sender. The
external accounting PostgreSQL, reporting SQL Server, batch and SFTP simulator
targets remain development-only. Azure platform PostgreSQL holds orchestration
state. Large input objects use `inputs/<tenant>/<object>` and move to cool
storage after 30 days. Retain referenced objects for replay and verify database
and blob recovery together.

AI is opt-in. Set the `ai` object with approved deployment names, model versions,
SKUs, capacities and index name. Prepare the [search index](ai-diagnostics.md#optional-azure-adapters)
with dimensions matching the embeddings before starting the indexer. Verify
model region, quota and budget independently. No paid evaluation runs in CI.

## Validate and recover

- Check API health and Entra sign-in, denied cross-tenant reads and a synthetic
  signed submission. Verify a large input round trip, a rotated secret, competing
  claims, Service Bus lock expiry, redelivery and dead-letter inspection in an
  authorized staging environment. Verify one business effect at the destination.
  Check that the timer dispatches due work once. Inspect queue depth, lag and
  errors before promotion.
- Traces carry W3C context through the outbox, broker, retries and outbound HTTP.
  Root sampling defaults to 10%. The workspace retains logs for 30 days.
  Metrics include transition outcomes, operation duration, queue depth and lag,
  lease recovery, discrepancies and AI tokens. SQL is authoritative. For local
  testing set `TELEMETRY_BACKEND=console` and `TRACE_SAMPLE_RATIO=1`.
- If migration fails, stop and inspect the job execution and Alembic revision.
  The script leaves serving images unchanged. If a later rollout fails, check
  each active digest. For a compatible schema, restore each changed service with
  `az containerapp update -g GROUP -n APP --image PRIOR_DIGEST_REFERENCE`.
  Restore the prior timer package if it changed. Verify readiness, queue
  movement and external effects before resuming. For an incompatible schema,
  stop writes, preserve evidence and use a reviewed forward fix or restore
  PostgreSQL to a separate server and reconcile effects. Never automatically
  downgrade data as part of application rollback.
- To retire an environment, stop new traffic and timer dispatch, drain or
  archive pending work, preserve required evidence, unlock retained registry
  artifacts when approved and review a separate Terraform destroy plan.
  Vault purge protection and retained backups may outlive the resource group.
  State storage and external Entra registrations have separate lifecycles.
