import asyncio
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from workflow_helpers import (
    FIRST,
    Sessions,
    fixture,
    headers,
    save,
    setup_draft,
    submit,
)

from integrateiq.core.config import Settings
from integrateiq.infrastructure.local_broker import LocalBroker, LocalJob
from integrateiq.modules.executions.models import Execution, Outbox, StepAttempt
from integrateiq.workers.__main__ import poll

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ROOT = "/api/v1/executions"
PAID = fixture()["fixtures"]["verify_payment"]


async def tick(sessions: Sessions, settings: Settings) -> None:
    await poll(sessions, LocalBroker(sessions), settings, once=True)


@pytest.mark.skipif(
    os.getenv("TEST_PAYMENT_SIMULATOR") != "1",
    reason="requires the local Compose payment simulator",
)
@pytest.mark.parametrize(
    ("payment_id", "status", "failure"),
    [("pay-001", "succeeded", None), ("pay-002", "failed", "payment_not_paid")],
)
@pytest.mark.usefixtures("sessions")
async def test_worker_cli_with_simulator(
    client: AsyncClient,
    app_settings: Settings,
    payment_id: str,
    status: str,
    failure: str | None,
) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    response = await client.post(
        url + "/executions",
        headers={"Idempotency-Key": "live"},
        json={**fixture()["event"], "payment_id": payment_id, "note": "x" * 70000},
    )
    assert response.status_code == 202
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "integrateiq.workers", "--once"],
        env={
            **os.environ,
            "LOCAL_STORAGE_PATH": str(app_settings.local_storage_path),
            "REST_ALLOWED_ORIGINS": '["http://127.0.0.1:18080"]',
        },
        timeout=30,
        check=True,
    )
    result = await timeline(client, UUID(response.json()["execution_id"]))
    assert result["status"] == status and result["failure_code"] == failure
    (attempt,) = result["steps"][0]["attempts"]
    assert attempt["http_status"] == 200 and UUID(attempt["trace_id"])


async def timeline(client: AsyncClient, execution_id: UUID) -> dict[str, Any]:
    response = await client.get(f"{ROOT}/{execution_id}", headers=headers("sam"))
    assert response.status_code == 200, response.text
    for private in (
        "pay-001",
        "total_minor",
        "output",
        "input_bytes",
        "private-value",
        "lease_owner",
        "fencing_token",
        "test-secret",
    ):
        assert private not in response.text
    return response.json()


async def make_due(sessions: Sessions) -> None:
    async with sessions.begin() as db:
        await db.execute(update(Execution).values(next_attempt_at=func.now()))
        await db.execute(
            update(Outbox)
            .where(Outbox.published_at.is_(None))
            .values(due_at=func.now())
        )


async def test_payment_intent_trace_and_scoped_history(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    msg = await submit(client, sessions)
    assert (await timeline(client, msg.execution_id))["steps"] == []

    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "http://127.0.0.1:18080/payments/pay-001"
        async with sessions.begin() as db:
            intent = (await db.scalars(select(StepAttempt))).one()
            assert intent.status == "running" and intent.finished_at is None
            assert request.headers["traceparent"].split("-")[1] == intent.trace_id.hex
            # The HTTP call must run after releasing the execution lock.
            await db.get(
                Execution,
                (msg.organization_id, msg.execution_id),
                with_for_update={"nowait": True},
            )
        return httpx.Response(200, json=PAID)

    transport = httpx.MockTransport(handle)
    with patch.object(
        httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
    ):
        await tick(sessions, app_settings)
    result = await timeline(client, msg.execution_id)
    assert result["status"] == "succeeded" and result["trigger"] == "manual"
    assert UUID(result["correlation_id"])
    (step,) = result["steps"]
    assert step["status"] == "succeeded"
    (attempt,) = step["attempts"]
    assert attempt["number"] == 1 and attempt["http_status"] == 200
    assert attempt["status"] == "succeeded" and UUID(attempt["trace_id"])
    assert attempt["finished_at"] >= attempt["started_at"]
    other = await submit(client, sessions)
    page = (await client.get(ROOT, params={"limit": 1})).json()
    assert page[0]["id"] == str(other.execution_id)
    older = await client.get(ROOT, params={"after": page[0]["id"]})
    assert [row["id"] for row in older.json()] == [str(msg.execution_id)]
    filters = {
        "status": "succeeded",
        "workflow_id": result["workflow_id"],
        "created_from": result["created_at"],
    }
    assert len((await client.get(ROOT, params=filters)).json()) == 1
    assert (
        await client.get(ROOT, params={"created_before": result["created_at"]})
    ).json() == []
    client.headers.update(headers("alex", "south"))
    assert (await client.get(ROOT)).json() == []
    assert (await client.get(f"{ROOT}/{msg.execution_id}")).status_code == 404
    assert (
        await client.get(ROOT, params={"after": str(msg.execution_id)})
    ).status_code == 404
    client.headers.clear()
    assert (await client.get(ROOT)).status_code == 401


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("payment_id", "another", "payment_id_mismatch"),
        ("status", "pending", "payment_not_paid"),
        ("amount_minor", 12501, "amount_mismatch"),
        ("currency", "EUR", "currency_mismatch"),
        ("amount_minor", True, "invalid_response"),
    ],
)
async def test_mandatory_payment_checks_without_custom_assertions(
    client: AsyncClient,
    sessions: Sessions,
    app_settings: Settings,
    field: str,
    value: object,
    code: str,
) -> None:
    url, draft = await setup_draft(client)
    draft["definition"]["steps"][0]["assert"] = []
    await save(client, url, draft)
    payload = fixture()
    payload["fixtures"]["verify_payment"][field] = value
    assert (await client.post(url + "/dry-run", json=payload)).status_code == 422
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    response = await client.post(
        url + "/executions",
        headers={"Idempotency-Key": "payment"},
        json=fixture()["event"],
    )
    execution_id = UUID(response.json()["execution_id"])
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={**PAID, field: value})
    )
    with patch.object(
        httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
    ):
        await tick(sessions, app_settings)
    result = await timeline(client, execution_id)
    assert result["status"] == "failed" and result["failure_code"] == code
    assert result["steps"][0]["attempts"][0]["error_code"] == code
    assert result["next_attempt_at"] is None


@pytest.mark.parametrize("status", [429, 503])
async def test_bounded_transient_payment_retry(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, status: int
) -> None:
    msg = await submit(client, sessions, max_attempts=2)
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status, headers={"Retry-After": "120"}, text="private-value"
        )

    transport = httpx.MockTransport(handle)
    with patch.object(
        httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
    ):
        await tick(sessions, app_settings)
        run = await timeline(client, msg.execution_id)
        assert run["status"] == "retry_wait" and run["retry_count"] == 1
        async with sessions() as db:
            retry = (
                await db.scalars(select(Outbox).where(Outbox.generation == 2))
            ).one()
            assert (retry.due_at - msg.due_at).total_seconds() >= 120
        await tick(sessions, app_settings)
        assert len(calls) == 1
        await make_due(sessions)
        await tick(sessions, app_settings)
        await tick(sessions, app_settings)
    run = await timeline(client, msg.execution_id)
    assert len(calls) == 2 and run["failure_code"] == "retries_exhausted"
    assert run["status"] == "failed" and run["next_attempt_at"] is None
    attempts = run["steps"][0]["attempts"]
    assert [a["number"] for a in attempts] == [1, 2]
    assert [a["http_status"] for a in attempts] == [status, status]
    assert len({a["trace_id"] for a in attempts}) == 2


async def test_process_restart_preserves_interrupted_attempt(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    msg = await submit(client, sessions)
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(Path(__file__).with_name("crash_worker.py")), "during_read"
    )
    assert await asyncio.wait_for(process.wait(), timeout=30) == 42
    initial = await timeline(client, msg.execution_id)
    intent = initial["steps"][0]["attempts"][0]
    assert intent["status"] == "running" and intent["finished_at"] is None
    async with sessions.begin() as db:
        await db.execute(update(Execution).values(lease_expires_at=func.now()))
        await db.execute(update(LocalJob).values(available_at=func.now()))
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=PAID)

    transport = httpx.MockTransport(handle)
    with patch.object(
        httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
    ):
        for _ in range(3):
            await tick(sessions, app_settings)
    result = await timeline(client, msg.execution_id)
    assert result["status"] == "succeeded" and len(calls) == 1
    first, second = result["steps"][0]["attempts"]
    assert first["trace_id"] == intent["trace_id"] and first["status"] == "interrupted"
    assert first["finished_at"] and first["error_code"] == "lease_expired"
    assert second["trace_id"] != first["trace_id"] and second["status"] == "succeeded"
    assert second["number"] == 2
    assert len((await client.get(ROOT)).json()) == 1


async def test_checkpointed_steps_and_pinned_connection(
    client: AsyncClient, sessions: Sessions, app_settings: Settings
) -> None:
    url, draft = await setup_draft(client)
    steps = draft["definition"]["steps"]
    skipped = deepcopy(steps[0])
    skipped.update(id="optional", when={"left": "event.included", "equals": True})
    skipped["assert"] = []
    followup = deepcopy(steps[0])
    followup["id"] = "followup"
    followup["mapping"]["fields"]["payment_id"]["from"] = (
        "steps.verify_payment.output.payment_id"
    )
    followup["assert"] = [{"left": "steps.followup.output.status", "equals": "paid"}]
    steps.extend([skipped, followup])
    draft["definition"]["retry_policy"] = {"max_attempts": 2, "jitter": False}
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    response = await client.post(
        url + "/executions",
        headers={"Idempotency-Key": "multi"},
        json={**fixture()["event"], "notes": "x" * 70000},
    )
    execution_id = UUID(response.json()["execution_id"])
    changed = await client.patch(
        "/api/v1/connections/" + steps[0]["connection_id"],
        json={**FIRST, "base_url": "https://partner.example"},
    )
    assert changed.status_code == 200
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        calls.append(request)
        if len(calls) in (1, 3):
            return httpx.Response(503)
        return httpx.Response(200, json=PAID)

    transport = httpx.MockTransport(handle)
    with patch.object(
        httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
    ):
        await tick(sessions, app_settings)
        await make_due(sessions)
        await tick(sessions, app_settings)
        await tick(sessions, app_settings)
        assert len(calls) == 2
        await tick(sessions, app_settings)
        await make_due(sessions)
        await tick(sessions, app_settings)
    run = await timeline(client, execution_id)
    assert run["status"] == "succeeded" and run["retry_count"] == 2
    assert [step["status"] for step in run["steps"]] == [
        "succeeded",
        "skipped",
        "succeeded",
    ]
    assert [len(step["attempts"]) for step in run["steps"]] == [2, 0, 2]
    assert len(calls) == 4


@pytest.mark.parametrize("case", ["disabled", "corrupt_file", "denied", "invalid_id"])
async def test_preflight_rejection_prevents_http(
    client: AsyncClient, sessions: Sessions, app_settings: Settings, case: str
) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    event = fixture()["event"]
    if case == "corrupt_file":
        event["notes"] = "x" * 70000
    if case == "invalid_id":
        event["payment_id"] = "../private-value"
    response = await client.post(
        url + "/executions", headers={"Idempotency-Key": "blocked"}, json=event
    )
    execution_id = UUID(response.json()["execution_id"])
    if case == "disabled":
        conn = draft["definition"]["steps"][0]["connection_id"]
        changed = await client.patch(
            "/api/v1/connections/" + conn, json={**FIRST, "enabled": False}
        )
        assert changed.status_code == 200
    if case == "denied":
        app_settings.rest_allowed_origins.clear()
    if case == "corrupt_file":
        (path,) = app_settings.local_storage_path.glob("*/*")
        path.write_bytes(b"{}")
    with patch(
        "integrateiq.connectors.rest.get_payment", side_effect=AssertionError
    ) as lookup:
        await tick(sessions, app_settings)
        lookup.assert_not_called()
    run = await timeline(client, execution_id)
    assert run["status"] == "failed"
    assert (
        run["failure_code"]
        == {
            "corrupt_file": "invalid_snapshot",
            "invalid_id": "invalid_payment_id",
            "disabled": "connection_unavailable",
            "denied": "connection_unavailable",
        }[case]
    )
    assert not any(step["attempts"] for step in run["steps"])


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (
            httpx.Response(307, headers={"Location": "https://private.example"}),
            "unexpected_http_status",
        ),
        (httpx.Response(403, text="private-value"), "unexpected_http_status"),
        (httpx.Response(200, content=b"x" * 16385), "response_too_large"),
        (
            httpx.Response(200, content=b'{"status":"paid","status":"pending"}'),
            "invalid_response",
        ),
    ],
)
async def test_permanent_partner_failures_are_bounded_and_sanitized(
    client: AsyncClient,
    sessions: Sessions,
    app_settings: Settings,
    response: httpx.Response,
    error: str,
) -> None:
    msg = await submit(client, sessions)
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return response

    transport = httpx.MockTransport(handle)
    with patch.object(
        httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
    ):
        await tick(sessions, app_settings)
    result = await timeline(client, msg.execution_id)
    assert len(calls) == 1
    assert result["failure_code"] == error and result["next_attempt_at"] is None
    assert result["steps"][0]["attempts"][0]["http_status"] == response.status_code


async def test_trace_survives_retry_without_exporting_payload(
    client: AsyncClient,
    sessions: Sessions,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from integrateiq.infrastructure import telemetry

    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "tracer", provider.get_tracer("test"))
    parents = []

    def handle(request: httpx.Request) -> httpx.Response:
        parents.append(request.headers["traceparent"])
        if len(parents) == 1:
            return httpx.Response(429, text="private-value")
        return httpx.Response(200, json=PAID)

    msg = await submit(client, sessions)
    transport = httpx.MockTransport(handle)
    with patch.object(
        httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
    ):
        await tick(sessions, app_settings)
        await make_due(sessions)
        await tick(sessions, app_settings)
    assert (await timeline(client, msg.execution_id))["status"] == "succeeded"
    assert len(parents) == 2 and parents[0] != parents[1]
    spans = exporter.get_finished_spans()
    chain = [
        s
        for s in spans
        if s.context and f"{s.context.trace_id:032x}" == parents[0].split("-")[1]
    ]
    names = [s.name for s in chain]
    assert (
        names.count("queue.consume")
        == names.count("queue.publish")
        == names.count("connector.rest")
        == 2
    )
    assert "http.request" in names and "execution.persist" in names
    assert not any(
        value in s.to_json()
        for s in spans
        for value in ("private-value", "pay-001", "test-secret")
    )
    provider.shutdown()


async def test_queue_measurement_uses_sql_ready_state(
    client: AsyncClient,
    sessions: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from integrateiq.infrastructure import telemetry
    from integrateiq.workers.__main__ import measure_queue

    reader = InMemoryMetricReader()
    metrics = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(telemetry, "metrics", metrics)
    await submit(client, sessions)
    await measure_queue(sessions)
    data = reader.get_metrics_data()
    assert data
    gauges = {
        m.name: m.data
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for m in scope.metrics
    }
    from opentelemetry.sdk.metrics.export import Gauge

    depth = gauges["queue.depth"]
    assert isinstance(depth, Gauge) and depth.data_points[0].value == 1
    lag = gauges["queue.lag"]
    assert isinstance(lag, Gauge) and lag.data_points[0].value >= 0
    metrics.shutdown()
