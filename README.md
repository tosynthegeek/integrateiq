# IntegrateIQ

IntegrateIQ is a multi-tenant integration and workflow orchestration project.
The current increment provides a FastAPI application, PostgreSQL storage,
local authentication, organization-scoped permissions and an audit trail.
Production identity integration is planned for a later phase.

## Run with Docker Compose

The API image includes Microsoft ODBC Driver 18 for the future SQL Server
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
can query memberships and audit events within two seconds. It returns HTTP 503
if the database is unreachable or the required tables are missing. The API
does not apply migrations on startup.

Stop the API with Ctrl+C. Use `docker compose stop postgres` to stop the
database and keep its data in the project volume.

## Configuration

Defaults work with Compose. To customize them, copy `.env.example` to `.env`.
Environment variables take precedence over the file.

| Variable | Behavior |
| --- | --- |
| `APP_ENV` | Defaults to `development`. Also accepts `test`, `staging` and `production`. |
| `APP_DEBUG` | Defaults to false. Allowed only in development and test. |
| `AUTH_BACKEND` | Defaults to `disabled`, so protected routes reject all credentials. Use `local_dev` only in development or test. |
| `LOCAL_AUTH_TOKENS` | JSON object mapping synthetic user subjects to distinct bearer tokens. Defaults to an empty object. |
| `DATABASE_URL` | SQLAlchemy `postgresql+asyncpg` URL for the API and Alembic. Defaults to the local Compose database on 127.0.0.1 port 55432. |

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

## Database design

Local development and CI use PostgreSQL 18. Azure Database for PostgreSQL
Flexible Server is the planned deployment target with the same migration history.
External PostgreSQL and SQL Server connections will use separate credentials.

A user is identified by issuer and subject. Each organization assigns that user
one role through a membership. Tenant-owned records that reference a member
should use the composite foreign key `(organization_id, user_id)`.
