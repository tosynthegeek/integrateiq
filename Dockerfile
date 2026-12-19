FROM python:3.14-slim-bookworm AS base
WORKDIR /app

FROM base AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY README.md ./
COPY src/ src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM base AS runtime
ADD --checksum=sha256:8434dcb8c346dc95fbd63dbece056c343704590b58b6a5c323d39acf52bf0b48 \
    https://packages.microsoft.com/config/debian/12/packages-microsoft-prod.deb /tmp/microsoft.deb
RUN dpkg -i /tmp/microsoft.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 libgssapi-krb5-2 \
    && rm -rf /var/lib/apt/lists/* /tmp/microsoft.deb

ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /app/.venv .venv/
COPY alembic.ini ./
COPY migrations/ migrations/
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /app --shell /usr/sbin/nologin integrateiq \
    && install -d -m 0700 -o 10001 -g 10001 /app/.local/storage /app/.local/sftp-keys
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health/ready', timeout=3).close()"]
CMD ["uvicorn", "integrateiq.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

# Release uses the dashboard built by the locked npm build in CI.
FROM runtime AS release
COPY frontend/dist/ /app/dashboard/

FROM runtime AS development
