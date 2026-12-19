"""Opt-in full workflow benchmark. Run via scripts/benchmark.sh."""

import asyncio
import hmac
import json
import math
import os
import random
import resource
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from partner_helpers import LOGISTICS, database, setup_shipping, stats
from pydantic import SecretStr
from sqlalchemy import select, text
from workflow_helpers import EXAMPLES, FIRST, Sessions, save

from integrateiq.connectors import postgres, sftp, shipments
from integrateiq.core.config import Settings, WebhookEndpoint
from integrateiq.infrastructure.local_broker import LocalBroker
from integrateiq.modules.executions.models import Execution
from integrateiq.modules.identity.seed import demo_id
from integrateiq.workers.__main__ import poll


def option(key: str, minimum: int, maximum: int) -> int:
    value = os.environ["BENCH_" + key]
    if (
        not value.isdecimal()
        or len(value) > len(str(maximum))
        or value != str(int(value))
        or not minimum <= int(value) <= maximum
    ):
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return int(value)


def percentiles(seconds: list[float]) -> dict[str, float]:
    ordered = sorted(seconds)
    return (
        {
            f"p{p}": round(1000 * ordered[math.ceil(len(seconds) * p / 100) - 1], 1)
            for p in (50, 95, 99)
        }
        if ordered
        else {}
    )


@dataclass
class Sample:
    order: str
    tenant: str
    retry: bool
    started: float = 0
    ack: float = 0
    finished: float = 0


async def register(client: AsyncClient, settings: Settings, tenant: str) -> UUID:
    url, draft = await setup_shipping(client, settings, tenant)
    draft["definition"]["trigger"] = {
        "type": "webhook",
        "event_type": "order.completed",
    }
    draft["definition"]["retry_policy"] = {"max_attempts": 3, "jitter": False}
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    endpoint = uuid4()
    settings.local_webhook_endpoints[endpoint] = WebhookEndpoint(
        organization_id=demo_id(tenant),
        workflow_id=UUID(url.split("/")[-1]),
        secret=SecretStr(secrets.token_hex(32)),
    )
    return endpoint


async def send(
    client: AsyncClient,
    endpoint: UUID,
    secret: SecretStr,
    sample: Sample,
    duplicate: bool,
) -> UUID:
    event = json.loads((EXAMPLES / "order-completed.json").read_text())
    speed = "slow" if sample.tenant == "south" else "fast"
    mode = "retry" if sample.retry else "ok"
    event["id"] = sample.order
    event["data"].update(
        order_id=sample.order, payment_id=f"bench-{speed}-{mode}-{sample.order[-32:]}"
    )
    body = json.dumps(event).encode()
    stamp = str(int(time.time()))
    signed = f"{endpoint}.{stamp}.".encode() + body
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": stamp,
        "X-Webhook-Signature": "sha256="
        + hmac.digest(secret.get_secret_value().encode(), signed, "sha256").hex(),
    }

    async def post() -> UUID:
        response = await client.post(
            f"/webhooks/v1/{endpoint}", headers=headers, content=body
        )
        assert response.status_code == 202, response.text
        return UUID(response.json()["execution_id"])

    sample.started = time.perf_counter()
    key = await post()
    sample.ack = time.perf_counter() - sample.started
    if duplicate:
        assert await post() == key
    return key


async def verify(sample: Sample, settings: Settings) -> None:
    tenant = demo_id(sample.tenant)
    assert await stats(sample.order, tenant) == {
        "creates": 1,
        "orders": 1,
        "lookups": 0,
    }
    row = await database(settings, tenant).lookup(
        postgres.LedgerKey(order_id=sample.order)
    )
    shipment = await sftp.Logistics(LOGISTICS, tenant, settings).download(
        shipments.Key(order_id=sample.order)
    )
    assert row and shipment
    assert row.erp_reference == shipment.erp_reference
    assert str(row.reference) == shipment.ledger_reference


@pytest.mark.integration
@pytest.mark.asyncio
async def test_workload(
    client: AsyncClient,
    sessions: Sessions,
    app_settings: Settings,
    simulator_keys: Path,
) -> None:
    total = option("EVENTS", 2, 10000)
    workers = option("WORKERS", 1, 8)
    concurrency = option("CONCURRENCY", 1, 64)
    rate = option("RETRY", 0, 100)
    tenants = ("north", "south")
    app_settings.local_sftp_keys = simulator_keys
    app_settings.sftp_host = "127.0.0.1"
    endpoints = {t: await register(client, app_settings, t) for t in tenants}
    client.headers.clear()
    failures = set(random.Random(42).sample(range(total), round(total * rate / 100)))
    samples = [
        Sample("BENCH-" + uuid4().hex, tenants[i % 2], i in failures)
        for i in range(total)
    ]
    accepted: dict[UUID, Sample] = {}
    ready = asyncio.Event()

    async def producer() -> None:
        for i, sample in pending:
            endpoint = endpoints[sample.tenant]
            key = await send(
                client,
                endpoint,
                app_settings.local_webhook_endpoints[endpoint].secret,
                sample,
                i % 5 == 0,
            )
            assert key not in accepted
            accepted[key] = sample
            ready.set()

    async def worker() -> None:
        await ready.wait()
        await poll(sessions, LocalBroker(sessions), app_settings, once=False)

    pending = enumerate(samples)
    start = time.perf_counter()
    async with asyncio.timeout(120 + total * 5), asyncio.TaskGroup() as group:
        tasks = [group.create_task(worker()) for _ in range(workers)]
        for _ in range(concurrency):
            group.create_task(producer())
        finished: set[UUID] = set()
        while len(finished) < total:
            await asyncio.sleep(0.05)
            batch = [key for key in accepted if key not in finished]
            if not batch:
                continue
            async with sessions() as db:
                results = await db.execute(
                    select(
                        Execution.id, Execution.status, Execution.failure_code
                    ).where(Execution.id.in_(batch), Execution.finished_at.is_not(None))
                )
            now = time.perf_counter()
            for key, status, code in results:
                assert status == "succeeded", (key, status, code, accepted[key])
                accepted[key].finished = now
                finished.add(key)
        elapsed = time.perf_counter() - start
        for task in tasks:
            task.cancel()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    async with sessions() as db:
        rows = (
            await db.execute(
                text("""
            SELECT a.execution_id, a.step_id, a.kind, a.http_status, a.started_at,
                   a.finished_at, o.due_at
            FROM step_attempts a JOIN outbox o ON o.organization_id=a.organization_id
              AND o.execution_id=a.execution_id AND o.generation=a.fencing_token
            ORDER BY a.started_at
        """)
            )
        ).all()
        assert await db.scalar(text("SELECT count(*) FROM executions")) == total
        assert (
            await db.scalar(
                text("SELECT count(*) FROM business_effects WHERE status='confirmed'")
            )
            == 3 * total
        )
    throttled = {r.execution_id: r.finished_at for r in rows if r.http_status == 429}
    assert set(throttled) == {key for key, sample in accepted.items() if sample.retry}
    recoveries = [
        (r.finished_at - throttled[r.execution_id]).total_seconds()
        for r in rows
        if r.execution_id in throttled
        and r.step_id == "verify_payment"
        and r.http_status == 200
    ]
    assert len(recoveries) == len(failures) and len(rows) == 4 * total + len(failures)
    writes = sum(r.kind == "write" for r in rows)
    assert writes == 3 * total
    for i in range(0, total, 4):
        await asyncio.gather(
            *(verify(sample, app_settings) for sample in samples[i : i + 4])
        )
    # Check both directions with a known delivered order from each tenant.
    for sample, other in zip(samples[:2], reversed(tenants), strict=True):
        partner = sftp.Logistics(LOGISTICS, demo_id(other), app_settings)
        assert await partner.download(shipments.Key(order_id=sample.order)) is None
    report = {
        "events": total,
        "workers": workers,
        "concurrency": concurrency,
        "duplicate_posts": math.ceil(total / 5),
        "retries": len(failures),
        "elapsed_s": round(elapsed, 2),
        "orders_per_second": round(total / elapsed, 3),
        "ack_ms": percentiles([s.ack for s in samples]),
        "completion_ms": percentiles([s.finished - s.started for s in samples]),
        "queue_to_attempt_ms": percentiles(
            [(r.started_at - r.due_at).total_seconds() for r in rows]
        ),
        "retry_recovery_ms": percentiles(recoveries),
        "tenant_completion_ms": {
            t: percentiles([s.finished - s.started for s in samples if s.tenant == t])
            for t in tenants
        },
        "peak_process_mib": round(
            rss / (1024**2 if sys.platform == "darwin" else 1024), 1
        ),
        "verified_effects": writes,
        "extra_writes": writes - 3 * total,
    }
    path = Path(".local") / f"benchmark-{total}-{workers}-{concurrency}-{rate}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n")
