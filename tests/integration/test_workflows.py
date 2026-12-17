import asyncio
from copy import deepcopy
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from workflow_helpers import FIRST, ROOT, fixture, headers, save, setup_draft

from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.permissions import Permission
from integrateiq.modules.identity.seed import demo_id
from integrateiq.modules.identity.service import require_organization_permission
from integrateiq.modules.workflows.models import Workflow

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_dry_run_is_read_only(client: AsyncClient, session: AsyncSession) -> None:
    url, draft = await setup_draft(client)
    assert (
        await client.post(url + "/publish", json={"expected_revision": 0})
    ).status_code == 409
    await save(client, url, draft)
    before = (await client.get(url)).json()
    assert before["draft_revision"] == 1 and before["published_version"] == 0
    with (
        patch(
            "httpx.AsyncHTTPTransport.handle_async_request",
            side_effect=AssertionError("Unexpected network call"),
        ) as network,
        patch(
            "sqlalchemy.ext.asyncio.AsyncSession.commit",
            side_effect=AssertionError("Unexpected commit"),
        ),
    ):
        assert (await client.post(url + "/validate", json=FIRST)).json() == {
            "valid": True
        }
        response = await client.post(url + "/dry-run", json=fixture())
        assert response.json() == [
            {
                "id": "verify_payment",
                "status": "passed",
                "mapped_input": {"payment_id": "pay-001"},
            }
        ]
        network.assert_not_called()
    assert (await client.get(url)).json() == before
    assert (await client.get(url + "/versions")).json() == []
    events = await session.scalars(
        select(AuditEvent.action)
        .where(AuditEvent.entity_id == UUID(before["id"]))
        .order_by(AuditEvent.created_at)
    )
    assert events.all() == ["workflow.created", "workflow.draft_saved"]


async def test_preview_uses_ordered_outputs_and_skips_steps(
    client: AsyncClient,
) -> None:
    url, draft = await setup_draft(client)
    steps = draft["definition"]["steps"]
    second = deepcopy(steps[0])
    second["id"] = "followup"
    second["mapping"]["fields"]["payment_id"]["from"] = (
        "steps.verify_payment.output.payment_id"
    )
    second["when"] = {"left": "event.followup", "equals": True}
    second["assert"] = [{"left": "steps.followup.output.status", "equals": "paid"}]
    steps.append(second)
    await save(client, url, draft)
    payload = fixture()
    skipped = await client.post(url + "/dry-run", json=payload)
    assert skipped.json()[1]["status"] == "skipped"
    payload["event"]["followup"] = True
    missing = await client.post(url + "/dry-run", json=payload)
    assert missing.status_code == 422 and "missing_fixture" in missing.text
    payload["fixtures"]["followup"] = payload["fixtures"]["verify_payment"]
    preview = await client.post(url + "/dry-run", json=payload)
    assert preview.json()[1]["mapped_input"] == {"payment_id": "pay-001"}


@pytest.mark.parametrize(
    "case",
    [
        "unknown_fixture",
        "missing_fixture",
        "assertion",
        "source_schema",
        "invalid_payment_id",
    ],
)
async def test_preview_errors_do_not_disclose_payload(
    client: AsyncClient, case: str
) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    body = fixture()
    if case == "unknown_fixture":
        body["fixtures"]["other"] = body["fixtures"]["verify_payment"]
    elif case == "missing_fixture":
        body["fixtures"] = {}
    elif case == "assertion":
        body["fixtures"]["verify_payment"]["status"] = "sensitive"
    elif case == "source_schema":
        body["event"]["currency"] = "sensitive"
    else:
        body["event"]["payment_id"] = "../sensitive"
    response = await client.post(url + "/dry-run", json=body)
    assert response.status_code == 422
    assert case in response.json()["message"]
    assert "sensitive" not in response.text


async def test_immutable_publication_and_revisions(
    client: AsyncClient, session: AsyncSession
) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    step = draft["definition"]["steps"][0]
    conn = "/api/v1/connections/" + step["connection_id"]
    edited = await client.patch(
        conn, json={"expected_revision": 1, "timeout_seconds": 2}
    )
    assert edited.json()["revision"] == 2
    a, b = await asyncio.gather(
        *(client.post(url + "/publish", json=FIRST) for _ in range(2))
    )
    assert a.status_code == b.status_code == 200
    original = a.json()
    assert original == b.json() and original["version"] == 1
    assert original["definition"]["steps"][0]["connection_revision"] == 1
    step["connection_revision"] = 2
    step["mapping"]["fields"]["payment_id"]["transform"] = "strip"
    draft["expected_revision"] = 1
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 409
    draft["expected_revision"] = 2
    unchanged = await client.put(url + "/draft", json=draft)
    assert unchanged.json()["draft_revision"] == 2
    updated = await client.post(url + "/publish", json={"expected_revision": 2})
    assert updated.json()["version"] == 2
    assert updated.json()["definition"]["steps"][0]["connection_revision"] == 2
    assert (await client.get(url + "/versions/1")).json() == original
    history = (await client.get(url + "/versions")).json()
    assert [row["version"] for row in history] == [2, 1]
    assert (await client.get(url + "/versions?before=2&limit=1")).json() == history[1:]
    assert "definition" not in history[0]
    events = (
        await session.scalars(
            select(AuditEvent).where(
                AuditEvent.entity_id == UUID(original["workflow_id"]),
                AuditEvent.action == "workflow.published",
            )
        )
    ).all()
    assert len(events) == 2
    with pytest.raises(DBAPIError, match="immutable"):
        await session.execute(
            text(
                "UPDATE workflow_versions SET definition = '{}' WHERE workflow_id=:id"
            ),
            {"id": UUID(original["workflow_id"])},
        )


async def test_stale_edits_and_previews_are_rejected(client: AsyncClient) -> None:
    url, draft = await setup_draft(client)
    changed = deepcopy(draft)
    changed["definition"]["trigger"] = {
        "type": "webhook",
        "event_type": "order.completed",
    }
    results = await asyncio.gather(
        *(client.put(url + "/draft", json=body) for body in [draft, changed])
    )
    assert sorted(result.status_code for result in results) == [200, 409]
    for route, body in [("dry-run", fixture()), ("validate", FIRST)]:
        response = await client.post(
            url + "/" + route, json={**body, "expected_revision": 0}
        )
        assert response.status_code == 409


async def test_revoked_connection_blocks_old_draft(client: AsyncClient) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    conn = "/api/v1/connections/" + draft["definition"]["steps"][0]["connection_id"]
    assert (
        await client.patch(conn, json={**FIRST, "enabled": False})
    ).status_code == 200
    for route, body in [
        ("validate", FIRST),
        ("dry-run", fixture()),
        ("publish", FIRST),
    ]:
        assert (await client.post(url + "/" + route, json=body)).status_code == 422
    assert (await client.get(url + "/versions")).json() == []


async def test_access_and_connection_isolation(client: AsyncClient) -> None:
    assert (await client.get(ROOT)).status_code == 401
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    for user, org in [("sam", "north"), ("alex", "south")]:
        assert (await client.get(ROOT, headers=headers(user, org))).status_code == 403
    assert (await client.get(url, headers=headers("tay", "north"))).status_code == 404
    client.headers.update(headers("tay", "south"))
    assert (await client.get(ROOT)).json() == []
    for path in ("", "/versions", "/versions/1"):
        assert (await client.get(url + path)).status_code == 404
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 404
    south = await client.post(ROOT, json={"name": "South"})
    save_url = ROOT + "/" + south.json()["id"] + "/draft"
    assert (await client.put(save_url, json=draft)).status_code == 422


@pytest.mark.parametrize(
    "case",
    [
        "unregistered",
        "revision",
        "url",
        "write",
        "retry",
        "reference",
        "trigger",
        "schema",
        "duplicate",
    ],
)
async def test_invalid_draft_never_saved(client: AsyncClient, case: str) -> None:
    url, draft = await setup_draft(client)
    definition = draft["definition"]
    step = definition["steps"][0]
    match case:
        case "unregistered":
            step["connection_id"] = str(uuid4())
        case "revision":
            step["connection_revision"] = 42
        case "url":
            step["operation"]["path"] = "https://other.example"
        case "write":
            step["operation"]["method"] = "POST"
        case "retry":
            definition["retry_policy"] = {
                "initial_delay_seconds": 80,
                "max_delay_seconds": 10,
            }
        case "reference":
            step["mapping"]["fields"]["payment_id"]["from"] = (
                "steps.later.output.payment_id"
            )
        case "trigger":
            definition["trigger"] = {"type": "webhook"}
        case "schema":
            step["mapping"]["target_schema"] = {"$ref": "https://other.example"}
        case "duplicate":
            definition["steps"].append(step)
    response = await client.put(url + "/draft", json=draft)
    assert response.status_code == 422
    assert (await client.get(url)).json()["draft"] is None


async def test_boolean_and_integer_literals_remain_distinct(
    client: AsyncClient,
) -> None:
    url, draft = await setup_draft(client)
    step = draft["definition"]["steps"][0]
    step["when"] = {"left": "event.flag", "equals": True}
    await save(client, url, draft)
    payload = fixture()
    payload["event"]["flag"] = 1
    assert (await client.post(url + "/dry-run", json=payload)).json()[0][
        "status"
    ] == "skipped"
    draft["expected_revision"] = 1
    step["when"]["equals"] = 1
    await save(client, url, draft)
    payload["expected_revision"] = 2
    assert (await client.post(url + "/dry-run", json=payload)).json()[0][
        "status"
    ] == "passed"


async def test_independent_workflows_do_not_lock_whole_tenant(
    client: AsyncClient, session: AsyncSession
) -> None:
    first, _ = await setup_draft(client)
    second, draft = await setup_draft(client)
    await require_organization_permission(
        session, demo_id("alex"), demo_id("north"), Permission.PUBLISH, lock="share"
    )
    await session.get(
        Workflow,
        (demo_id("north"), UUID(first.rsplit("/", 1)[1])),
        with_for_update=True,
    )
    async with asyncio.timeout(5):
        await save(client, second, draft)
    summary = (await client.get(ROOT + "?limit=1")).json()
    assert len(summary) == 1 and "draft" not in summary[0]
    page = (await client.get(ROOT + "?after=" + summary[0]["id"])).json()
    assert page and all(item["id"] > summary[0]["id"] for item in page)


async def test_published_catalog_is_scoped_and_omits_drafts(
    client: AsyncClient,
) -> None:
    url, draft = await setup_draft(client)
    await save(client, url, draft)
    catalog = ROOT + "/published"
    workflow_id = url.split("/")[-1]
    assert not any(w["id"] == workflow_id for w in (await client.get(catalog)).json())
    assert (await client.post(url + "/publish", json=FIRST)).status_code == 200
    draft.update(FIRST)
    draft["definition"]["trigger"] = {"type": "webhook", "event_type": "changed"}
    await save(client, url, draft)
    client.headers.update(headers("sam"))
    assert (await client.get(url)).status_code == 403
    expected = {
        "id": workflow_id,
        "payment_only": True,
        "name": "Order check",
        "trigger": "manual",
        "version": 1,
    }
    assert expected in (await client.get(catalog)).json()
    client.headers.update(headers())
    await client.post(url + "/publish", json={"expected_revision": 2})
    rows = (await client.get(catalog)).json()
    assert {**expected, "trigger": "webhook", "version": 2} in rows
    assert expected not in rows
    assert (await client.get(catalog, params={"limit": 1})).json() == rows[:1]
    assert (await client.get(catalog, params={"after": rows[0]["id"]})).json() == rows[
        1:
    ]
    client.headers.update(headers("alex", "south"))
    assert not any(w["id"] == workflow_id for w in (await client.get(catalog)).json())
    client.headers.clear()
    assert (await client.get(catalog)).status_code == 401
