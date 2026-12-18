import asyncio
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from workflow_helpers import headers

from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.seed import demo_id

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ROOT = "/api/v1/members"


async def test_membership_lifecycle_and_last_admin(
    client: AsyncClient, session: AsyncSession
) -> None:
    client.headers.update(headers())
    alex, sam, tay = (
        ROOT + "/" + str(demo_id(name)) for name in ("alex", "sam", "tay")
    )
    assert (await client.get(ROOT, headers=headers("sam"))).status_code == 403
    assert (await client.get(ROOT, headers=headers("tay"))).status_code == 404
    rows = (await client.get(ROOT)).json()
    assert {r["display_name"] for r in rows} == {"Sam", "Alex"}
    assert (await client.get(ROOT + "?after=" + rows[0]["user_id"])).json() == rows[1:]
    add = {"role": "viewer", "expected_revision": 0}
    assert (await client.put(ROOT + "/" + str(uuid4()), json=add)).status_code == 404
    assert (await client.put(tay, json=add, headers=headers("sam"))).status_code == 403
    assert (await client.put(tay, json=add)).json()["revision"] == 1
    assert (await client.put(tay, json=add)).status_code == 409
    assert (
        await client.get("/api/v1/executions", headers=headers("tay"))
    ).status_code == 200
    remove = {"role": None, "expected_revision": 1}
    assert (await client.put(tay, json=remove)).json()["active"] is False
    assert (
        await client.get("/api/v1/executions", headers=headers("tay"))
    ).status_code == 404
    assert (await client.get(ROOT, headers=headers("tay", "south"))).status_code == 200
    restored = await client.put(tay, json={"role": "operator", "expected_revision": 2})
    assert restored.json()["active"] and restored.json()["revision"] == 3
    assert (await client.put(alex, json=remove)).status_code == 409
    assert (
        await client.put(sam, json={"role": "admin", "expected_revision": 1})
    ).status_code == 200
    results = await asyncio.gather(
        client.put(alex, json=remove),
        client.put(
            sam, json={"role": None, "expected_revision": 2}, headers=headers("sam")
        ),
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    events = await session.scalars(
        select(AuditEvent.action).filter_by(
            organization_id=demo_id("north"),
            entity_id=demo_id("tay"),
            actor_id=demo_id("alex"),
        )
    )
    assert sorted(events) == [
        "membership.added",
        "membership.restored",
        "membership.revoked",
    ]
