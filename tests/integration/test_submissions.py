import asyncio
import hmac
import json
import time
from hashlib import sha256
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from workflow_helpers import FIRST, fixture, headers, save, setup_draft

from integrateiq.core.config import Settings, WebhookEndpoint
from integrateiq.infrastructure import payloads
from integrateiq.modules.executions.models import Execution, Outbox, TriggerEvent
from integrateiq.modules.identity.seed import demo_id
from integrateiq.modules.triggers import inputs

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
TENANT = demo_id("north")
SECRET = "local-test-only-webhook-key-123456789"
EVENT = fixture()["event"]
TRIGGER = {"type": "webhook", "event_type": "order.completed"}
KEY = {"Idempotency-Key": "order-42"}


async def publish(
    client: AsyncClient, *, webhook: bool = False
) -> tuple[str, dict[str, Any]]:
    url, draft = await setup_draft(client)
    if webhook:
        draft["definition"]["trigger"] = TRIGGER
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    return url, draft


def register(settings: Settings, url: str, tenant: UUID = TENANT) -> UUID:
    endpoint = uuid4()
    settings.local_webhook_endpoints[endpoint] = WebhookEndpoint(
        organization_id=tenant,
        workflow_id=UUID(url.rsplit("/", 1)[1]),
        secret=SecretStr(SECRET),
    )
    return endpoint


def signed(endpoint: UUID, body: bytes, offset: int = 0) -> dict[str, str]:
    stamp = int(time.time()) + offset
    message = f"{endpoint}.{stamp}.".encode() + body
    signature = hmac.new(SECRET.encode(), message, "sha256").hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": str(stamp),
        "X-Webhook-Signature": f"sha256={signature}",
    }


def envelope(**changes: Any) -> bytes:
    return json.dumps(
        {"id": "evt-42", "type": "order.completed", "data": EVENT, **changes}
    ).encode()


async def counts(session: AsyncSession) -> list[int | None]:
    return [
        await session.scalar(select(func.count()).select_from(model))
        for model in (TriggerEvent, Execution, Outbox)
    ]


@pytest.mark.parametrize("webhook", [False, True])
async def test_concurrent_delivery_and_republication(
    client: AsyncClient, session: AsyncSession, app_settings: Settings, webhook: bool
) -> None:
    url, draft = await publish(client, webhook=webhook)
    endpoint = register(app_settings, url)
    body = envelope() if webhook else json.dumps(EVENT).encode()
    path = f"/webhooks/v1/{endpoint}" if webhook else url + "/executions"
    client.headers.clear()
    auth = (
        signed(endpoint, body)
        if webhook
        else {
            **headers("sam"),
            **KEY,
            "Content-Type": "application/json",
            "Expected-Version": "1",
        }
    )
    if webhook:
        auth["X-Organization-ID"] = str(demo_id("south"))
    before = await counts(session)
    responses = await asyncio.gather(
        *(client.post(path, headers=auth, content=body) for _ in range(6))
    )
    result = responses[0].json()
    assert all(r.status_code == 202 and r.json() == result for r in responses)
    assert result["status"] == "pending" and result["workflow_version"] == 1
    execution_id = UUID(result["execution_id"])
    execution = await session.get(Execution, (TENANT, execution_id))
    assert execution and execution.workflow_id == UUID(url.rsplit("/", 1)[1])
    receipt = await session.get(TriggerEvent, (TENANT, execution.trigger_event_id))
    assert receipt and receipt.input_bytes and json.loads(receipt.input_bytes) == EVENT
    assert receipt.input_hash == sha256(receipt.input_bytes).digest()
    assert receipt.input_size == len(receipt.input_bytes) and receipt.object_id is None
    assert receipt.actor_id == (None if webhook else demo_id("sam"))
    assert receipt.trigger_id == (endpoint if webhook else execution.workflow_id)
    assert str(receipt.correlation_id) in {
        r.headers["X-Correlation-ID"] for r in responses
    }
    dispatch = (
        await session.scalars(
            select(Outbox).where(
                Outbox.organization_id == TENANT, Outbox.execution_id == execution_id
            )
        )
    ).one()
    assert len({receipt.id, execution_id, dispatch.id}) == 3
    assert dispatch.generation == execution.generation == 1
    assert dispatch.message_type == "execution.requested"
    assert dispatch.attempts == 0 and dispatch.published_at is None

    changed = {**EVENT, "total_minor": 42}
    conflict = envelope(data=changed) if webhook else json.dumps(changed).encode()
    rejected = await client.post(
        path, headers=signed(endpoint, conflict) if webhook else auth, content=conflict
    )
    assert rejected.status_code == 409
    client.headers.update(headers())
    draft.update(FIRST)
    draft["definition"]["trigger"] = {"type": "manual"} if webhook else TRIGGER
    await save(client, url, draft)
    assert (
        await client.post(url + "/publish", json={"expected_revision": 2})
    ).status_code == 200
    retry = json.dumps(json.loads(body), sort_keys=True, indent=2).encode()
    repeated = await client.post(
        path, headers=signed(endpoint, retry) if webhook else auth, content=retry
    )
    assert repeated.status_code == 202 and repeated.json() == result
    if not webhook:
        assert (
            await client.post(
                path, headers={**auth, "Idempotency-Key": "new"}, content=body
            )
        ).status_code == 409
    assert await counts(session) == [n + 1 for n in before if n is not None]


async def test_manual_access_and_validation(
    client: AsyncClient, session: AsyncSession
) -> None:
    url, draft = await setup_draft(client)
    path = url + "/executions"
    before = await counts(session)
    assert (await client.post(path, headers=KEY, json=EVENT)).status_code == 409
    await save(client, url, draft)
    await client.post(url + "/publish", json=FIRST)
    client.headers.clear()
    for identity, status in [
        ({}, 401),
        (headers("alex", "south"), 403),
        (headers("tay", "south"), 404),
        (headers("sam", "south"), 404),
    ]:
        response = await client.post(path, headers={**identity, **KEY}, json=EVENT)
        assert response.status_code == status
    client.headers.update(headers("sam"))
    stale = await client.post(
        path, headers={**KEY, "Expected-Version": "2"}, json=EVENT
    )
    assert stale.status_code == 409
    assert await counts(session) == before
    assert (await client.post(path, json=EVENT)).status_code == 422
    for key in ("", "a b", "x" * 129):
        assert (
            await client.post(path, headers={"Idempotency-Key": key}, json=EVENT)
        ).status_code == 422
    assert (
        await client.post(path, headers=KEY, json={"currency": "USD"})
    ).status_code == 422
    assert await counts(session) == before
    assert (await client.post(path, headers=KEY, json=EVENT)).status_code == 202


async def test_same_key_scoped_to_workflow(client: AsyncClient) -> None:
    first, _ = await publish(client)
    second, _ = await publish(client)
    results = [
        await client.post(url + "/executions", headers=KEY, json=EVENT)
        for url in (first, second)
    ]
    assert all(r.status_code == 202 for r in results)
    assert results[0].json()["execution_id"] != results[1].json()["execution_id"]


async def test_webhook_authentication_precedes_parsing(
    client: AsyncClient,
    session: AsyncSession,
    app_settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    url, _ = await publish(client, webhook=True)
    endpoint = register(app_settings, url)
    other = register(app_settings, url)
    body = envelope()
    before = await counts(session)
    for target, raw, auth in [
        (endpoint, body, {"Content-Type": "application/json"}),
        (endpoint, body, signed(endpoint, body, -310)),
        (endpoint, body, signed(endpoint, body, 310)),
        (endpoint, body + b" ", signed(endpoint, body)),
        (endpoint, b"malformed-private-value", signed(endpoint, body)),
        (endpoint, envelope(id="evt-43"), signed(endpoint, body)),
        (other, body, signed(endpoint, body)),
        (uuid4(), body, signed(endpoint, body)),
    ]:
        response = await client.post(
            f"/webhooks/v1/{target}", headers=auth, content=raw
        )
        assert response.status_code == 401
        assert response.json()["message"] == "Invalid webhook signature"
    for raw in [
        b"malformed-private-value",
        envelope(type="refund"),
        envelope(data={}),
        envelope(id=""),
        envelope(organization_id=str(TENANT)),
    ]:
        response = await client.post(
            f"/webhooks/v1/{endpoint}", headers=signed(endpoint, raw), content=raw
        )
        assert response.status_code == 422
        assert "private-value" not in response.text
    assert (
        await client.post(url + "/executions", headers=KEY, json=EVENT)
    ).status_code == 409
    logs = capsys.readouterr().out
    for private in [SECRET, "sha256=", "evt-42", "private-value", str(endpoint)]:
        assert private not in logs
    assert await counts(session) == before


async def test_endpoint_must_belong_to_active_tenant(
    client: AsyncClient, app_settings: Settings, session: AsyncSession
) -> None:
    url, _ = await publish(client, webhook=True)
    body = envelope()
    foreign = register(app_settings, url, demo_id("south"))
    active = register(app_settings, url)
    await session.execute(
        text("UPDATE organizations SET status='disabled' WHERE id=:id"), {"id": TENANT}
    )
    await session.commit()
    try:
        for endpoint in [foreign, active]:
            response = await client.post(
                f"/webhooks/v1/{endpoint}", headers=signed(endpoint, body), content=body
            )
            assert response.status_code == 404
    finally:
        await session.execute(
            text("UPDATE organizations SET status='active' WHERE id=:id"),
            {"id": TENANT},
        )
        await session.commit()


async def test_large_inputs_and_storage_failure(
    client: AsyncClient, app_settings: Settings, session: AsyncSession
) -> None:
    url, _ = await publish(client)
    path = url + "/executions"
    large = {**EVENT, "extra": "x" * 65536}
    before = await counts(session)
    with patch.object(payloads, "save_input", side_effect=OSError("private-path")):
        failed = await client.post(path, headers=KEY, json=large)
        assert failed.status_code == 503 and "private-path" not in failed.text
    assert await counts(session) == before
    first, retry = await asyncio.gather(
        *(client.post(path, headers=KEY, json=large) for _ in range(2))
    )
    assert (
        first.status_code == retry.status_code == 202 and retry.json() == first.json()
    )
    execution = await session.get(
        Execution, (TENANT, UUID(first.json()["execution_id"]))
    )
    assert execution
    receipt = await session.get(TriggerEvent, (TENANT, execution.trigger_event_id))
    assert receipt and receipt.input_bytes is None and receipt.object_id
    assert len(list((app_settings.local_storage_path / TENANT.hex).iterdir())) == 1
    saved = payloads.read_input(
        app_settings.local_storage_path,
        TENANT,
        receipt.object_id,
        receipt.input_size,
        receipt.input_hash,
    )
    assert json.loads(saved) == large


async def test_failure_at_sql_commit_rolls_back_all_rows(
    client: AsyncClient, session: AsyncSession
) -> None:
    url, _ = await publish(client)
    before = await counts(session)
    # Force the server to reject COMMIT after all three INSERTs have succeeded.
    await session.execute(
        text("""
        CREATE FUNCTION reject_dispatch() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'private database failure'; END; $$
    """)
    )
    await session.execute(
        text("""
        CREATE CONSTRAINT TRIGGER reject_dispatch AFTER INSERT ON outbox
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION reject_dispatch()
    """)
    )
    await session.commit()
    try:
        failed = await client.post(url + "/executions", headers=KEY, json=EVENT)
        assert failed.status_code == 503
        assert "private database" not in failed.text
        assert await counts(session) == before
    finally:
        await session.execute(text("DROP TRIGGER reject_dispatch ON outbox"))
        await session.execute(text("DROP FUNCTION reject_dispatch()"))
        await session.commit()
    assert (
        await client.post(url + "/executions", headers=KEY, json=EVENT)
    ).status_code == 202


async def test_body_limit_even_without_content_length(client: AsyncClient) -> None:
    async def chunks():
        yield b" " * inputs.MAX_BODY_BYTES
        yield b"{}"

    path = f"/webhooks/v1/{uuid4()}"
    response = await client.post(
        path, content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    assert (await client.post(path, content=b"{}")).status_code == 415


async def test_retry_after_commit_response_is_lost(
    client: AsyncClient, session: AsyncSession
) -> None:
    url, _ = await publish(client)
    path = url + "/executions"
    large = {**EVENT, "extra": "x" * 65536}
    commit = AsyncSession.commit

    async def lose_response(db: AsyncSession) -> None:
        await commit(db)
        raise ConnectionResetError()

    with patch.object(AsyncSession, "commit", lose_response):
        assert (await client.post(path, headers=KEY, json=large)).status_code == 503
    original = (
        await session.scalars(
            select(Execution).where(
                Execution.organization_id == TENANT,
                Execution.workflow_id == UUID(url.rsplit("/", 1)[1]),
            )
        )
    ).one()
    receipt = await session.get(TriggerEvent, (TENANT, original.trigger_event_id))
    assert receipt and receipt.object_id
    with patch.object(payloads, "save_input", side_effect=AssertionError):
        retry = await client.post(path, headers=KEY, json=large)
    assert retry.status_code == 202 and retry.json()["execution_id"] == str(original.id)
