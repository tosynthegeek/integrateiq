# API reference

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

FastAPI serves the interactive [Swagger UI](http://127.0.0.1:8000/docs) and [OpenAPI schema](http://127.0.0.1:8000/openapi.json) with request bodies, validation rules and response models. Start the [local API](development.md#run-with-docker-compose) and [enable authentication](security.md#try-local-authentication) first.

## Make a request

Use a bearer token for the profile and select a membership with `X-Organization-ID` for tenant operations. Replace the example values in your shell.

```sh
base=http://127.0.0.1:8000/api/v1
token=demo-alex
curl --fail -H "Authorization: Bearer $token" "$base/me"
org='<organization UUID from the profile>'
curl --fail -H "Authorization: Bearer $token" -H "X-Organization-ID: $org" "$base/executions?limit=10"
```

See [manual submissions](workflow-engine.md#manual-run) for idempotency keys, [webhooks](workflow-engine.md#local-signed-webhook) for signature construction and [gateway operations](workflow-engine.md#call-a-published-gateway) for inline reads. HTTP 202 means a request was accepted. Use the returned execution ID to follow the outcome. After a revision conflict (409), refresh the resource and review any changed actions.

## Routes

Paths below include their full prefix. The webhook has its own signature and the [internal scheduler](workflow-engine.md#schedule-a-workflow) uses separate authorization. The public health checks and authentication configuration require no user token.

| Method | Path | Operation |
| --- | --- | --- |
| `POST` | `/api/v1/assistant/conversations` | Start |
| `GET` | `/api/v1/assistant/conversations/{key}` | History |
| `POST` | `/api/v1/assistant/conversations/{key}/messages` | Ask |
| `GET` | `/api/v1/audit` | History |
| `GET` | `/api/v1/auth/config` | Auth Config |
| `GET` | `/api/v1/connections` | Connections |
| `POST` | `/api/v1/connections` | Create Connection |
| `GET` | `/api/v1/connections/{connection_id}` | Get Connection |
| `PATCH` | `/api/v1/connections/{connection_id}` | Update Connection |
| `POST` | `/api/v1/connections/{connection_id}/test` | Test Connection |
| `GET` | `/api/v1/dead-letters` | History |
| `POST` | `/api/v1/dead-letters/{message_id}/redrive` | Redrive |
| `GET` | `/api/v1/documents` | Documents |
| `POST` | `/api/v1/documents` | Create |
| `GET` | `/api/v1/documents/search` | Lookup |
| `PUT` | `/api/v1/documents/{document_id}` | Revise |
| `DELETE` | `/api/v1/documents/{document_id}` | Revoke |
| `GET` | `/api/v1/executions` | Executions |
| `GET` | `/api/v1/executions/{execution_id}` | Timeline |
| `POST` | `/api/v1/executions/{execution_id}/cancel` | Cancel |
| `POST` | `/api/v1/executions/{execution_id}/replay` | Replay |
| `GET` | `/api/v1/executions/{execution_id}/replay-preview` | Preview |
| `POST` | `/api/v1/gateway/{operation_id}` | Invoke |
| `GET` | `/api/v1/incidents` | Incidents |
| `GET` | `/api/v1/incidents/alert-policy` | Policy |
| `PUT` | `/api/v1/incidents/alert-policy` | Configure |
| `GET` | `/api/v1/incidents/{incident_id}` | Detail |
| `POST` | `/api/v1/incidents/{incident_id}/diagnose` | Diagnose |
| `GET` | `/api/v1/incidents/{incident_id}/diagnosis` | Latest |
| `POST` | `/api/v1/incidents/{incident_id}/{action}` | Transition |
| `GET` | `/api/v1/me` | Profile |
| `GET` | `/api/v1/members` | Members |
| `PUT` | `/api/v1/members/{user_id}` | Change |
| `GET` | `/api/v1/metrics/summary` | Report |
| `PATCH` | `/api/v1/organizations/{organization_id}` | Rename |
| `GET` | `/api/v1/proposals` | History |
| `POST` | `/api/v1/proposals` | Propose |
| `POST` | `/api/v1/proposals/{key}/apply` | Apply |
| `POST` | `/api/v1/proposals/{key}/approve` | Approve |
| `GET` | `/api/v1/reconciliation/rules` | Rules |
| `POST` | `/api/v1/reconciliation/rules` | Create |
| `GET` | `/api/v1/reconciliation/rules/{rule_id}` | Inspect Rule |
| `PUT` | `/api/v1/reconciliation/rules/{rule_id}` | Revise |
| `POST` | `/api/v1/reconciliation/rules/{rule_id}/runs` | Start |
| `GET` | `/api/v1/reconciliation/rules/{rule_id}/runs` | History |
| `GET` | `/api/v1/reconciliation/runs/{run_id}` | Detail |
| `POST` | `/api/v1/workflows` | Create |
| `GET` | `/api/v1/workflows` | Workflows |
| `GET` | `/api/v1/workflows/published` | Published Workflows |
| `GET` | `/api/v1/workflows/{workflow_id}` | Inspect Workflow |
| `GET` | `/api/v1/workflows/{workflow_id}/checkpoints/{step_id}` | Checkpoint Status |
| `PUT` | `/api/v1/workflows/{workflow_id}/draft` | Save |
| `POST` | `/api/v1/workflows/{workflow_id}/dry-run` | Dry Run |
| `POST` | `/api/v1/workflows/{workflow_id}/executions` | Manual |
| `POST` | `/api/v1/workflows/{workflow_id}/publish` | Publish |
| `GET` | `/api/v1/workflows/{workflow_id}/quarantine` | Quarantined Rows |
| `GET` | `/api/v1/workflows/{workflow_id}/schedule` | Schedule Status |
| `POST` | `/api/v1/workflows/{workflow_id}/validate` | Validate |
| `GET` | `/api/v1/workflows/{workflow_id}/versions` | Versions |
| `GET` | `/api/v1/workflows/{workflow_id}/versions/{version}` | Inspect Version |
| `GET` | `/health/live` | Liveness |
| `GET` | `/health/ready` | Readiness |
| `POST` | `/webhooks/v1/{endpoint_id}` | Webhook |

## Examples by task

- [Register a connection](connectors.md#try-a-rest-connection) and [publish a version](workflow-engine.md#save-preview-and-publish-a-workflow)
- [Inspect an execution](workflow-engine.md#verify-a-payment-and-inspect-the-result) or [request a replay](reliability.md#cancel-resume-or-replay-an-execution)
- [Investigate an incident](reliability.md#incident-api), [request diagnosis](ai-diagnostics.md#diagnose-an-incident) and [approve a proposal](reliability.md#proposal-api)
- [Review metrics](reliability.md#operational-metrics) and [manage memberships and dead letters](security.md#manage-access-and-dead-letters)
