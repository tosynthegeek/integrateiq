# IntegrateIQ

IntegrateIQ is a multi-tenant integration and workflow orchestration project.
The first increment provides a FastAPI application, typed settings and health
checks. It has no database or cloud dependencies at runtime yet.

## Run locally

Use Python 3.14 and uv. CI uses uv 0.11.16.

```sh
uv sync --locked
uv run --locked integrateiq
```

Open [the API docs](http://127.0.0.1:8000/docs) or check both probes.

```sh
curl --fail http://127.0.0.1:8000/health/live
curl --fail http://127.0.0.1:8000/health/ready
```

Liveness reports that the process can respond. Readiness currently reports
successful application startup. The database readiness check will arrive with
persistence.

Configuration is optional. Copy `.env.example` to `.env` to override the defaults.
Environment variables take precedence. `APP_ENV` accepts `development` (default),
`test`, `staging` and `production`. `APP_DEBUG` defaults to false. Enabling debug
in staging or production prevents startup.

## Verify changes

```sh
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked pyright
uv run --locked pytest
```

## Database plan

Local development and CI will use PostgreSQL with the same major version and
Alembic migrations as Azure Database for PostgreSQL Flexible Server. External
PostgreSQL and SQL Server connections will use separate credentials from
platform storage.
