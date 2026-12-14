"""Alert rules over HTTP and in the worker (`MACHINE_INSIGHT_PLAN` 3.3)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.common.ports.event_bus import EventBus
from src.app.application.common.ports.task_queue import TaskStore
from src.app.worker.registry import task_registry
from src.app.worker.runner import Worker, WorkerConfig
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import HEARTBEAT, enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, verified

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


async def evaluate(app: FastAPI) -> None:
    container = app.state.dishka_container
    worker = Worker(
        container,
        await container.get(TaskStore),
        await container.get(EventBus),
        task_registry(),
        WorkerConfig(),
    )
    await worker.evaluate_alerts()


async def rules(client: httpx.AsyncClient, headers: dict[str, str], workspace: str) -> list[Any]:
    listed = await client.get(f"{WORKSPACES}/{workspace}/alert-rules", headers=headers)
    assert listed.status_code == 200, listed.text
    body: list[Any] = listed.json()
    return body


async def open_alerts(
    client: httpx.AsyncClient, headers: dict[str, str], workspace: str
) -> list[tuple[str, str]]:
    found = await client.get(f"{WORKSPACES}/{workspace}/alerts", headers=headers)
    assert found.status_code == 200, found.text
    return [(item["rule"]["name"], item["state"]) for item in found.json()["items"]]


async def deliveries(migrated_url: str) -> list[str]:
    rows = await sql(
        migrated_url,
        "SELECT n.event FROM notification_deliveries d "
        "JOIN notifications n ON n.id = d.notification_id ORDER BY d.id",
    )
    return [str(row[0]) for row in rows]


async def subscribe(
    client: httpx.AsyncClient, headers: dict[str, str], workspace: str, email: str
) -> None:
    created = await client.post(
        f"{WORKSPACES}/{workspace}/channels",
        headers=headers,
        json={
            "kind": "email",
            "target": email,
            "events": ["alert.firing", "alert.resolved"],
        },
    )
    assert created.status_code == 201, created.text


async def test_a_new_workspace_has_three_default_rules_and_only_an_admin_changes_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )

    defaults = await rules(client, owner, workspace)
    seen = await rules(client, viewer, workspace)
    refused = await client.post(
        f"{WORKSPACES}/{workspace}/alert-rules",
        headers=viewer,
        json={"name": "x", "metric": "cpu", "threshold": 50, "for_minutes": 5},
    )

    assert sorted(rule["name"] for rule in defaults) == [
        "Disk almost full",
        "Machine silent",
        "Memory almost exhausted",
    ]
    assert len(seen) == 3 and refused.status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "metric": "silent", "threshold": 0, "for_minutes": 5},
        {"name": "x", "metric": "cpu", "threshold": 50, "for_minutes": 0},
        {"name": "x", "metric": "cpu", "threshold": 150, "for_minutes": 5},
        {"name": "x", "metric": "cpu", "threshold": 50, "for_minutes": 5, "mount": "/"},
        {"name": "x", "metric": "disk_percent", "threshold": 50, "for_minutes": 5, "mount": "data"},
        {"name": "x", "metric": "cpu", "threshold": 50, "for_minutes": 5, "selector": ["Bad Key"]},
    ],
)
async def test_a_rule_that_could_never_mean_anything_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, body: dict[str, Any]
) -> None:
    owner, workspace = await team(client, mailbox)

    refused = await client.post(f"{WORKSPACES}/{workspace}/alert-rules", headers=owner, json=body)

    assert refused.status_code == 422, refused.text
    assert len(await rules(client, owner, workspace)) == 3


async def test_a_silent_machine_is_told_once_and_resolves_once_it_beats_again(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, app: FastAPI
) -> None:
    owner, workspace = await team(client, mailbox)
    await subscribe(client, owner, workspace, "owner@example.com")
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")
    await sql(
        migrated_url,
        "UPDATE machines SET heartbeat_seconds = 30, last_seen_at = now() - interval '10 minutes' "
        f"WHERE id = '{machine['machine_id']}'",
    )

    await evaluate(app)
    await evaluate(app)
    during = await open_alerts(client, owner, workspace)
    await client.post(
        HEARTBEAT,
        headers=bearer(machine["credential"]),
        json={"protocol": 2, "heartbeat_seconds": 30},
    )
    await evaluate(app)
    await evaluate(app)

    assert during == [("Machine silent", "firing")]
    assert await deliveries(migrated_url) == ["alert.firing", "alert.resolved"]
    assert await open_alerts(client, owner, workspace) == []


async def test_a_muted_rule_still_shows_its_alert_but_tells_nobody(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, app: FastAPI
) -> None:
    owner, workspace = await team(client, mailbox)
    await subscribe(client, owner, workspace, "owner@example.com")
    silent = next(r for r in await rules(client, owner, workspace) if r["metric"] == "silent")
    muted = await client.post(
        f"/api/v1/alert-rules/{silent['id']}/mute", headers=owner, json={"minutes": 60}
    )
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")
    await sql(
        migrated_url,
        f"UPDATE machines SET last_seen_at = now() - interval '2 hours' "
        f"WHERE id = '{machine['machine_id']}'",
    )

    await evaluate(app)

    assert muted.status_code == 200 and muted.json()["muted_until"] is not None
    assert await open_alerts(client, owner, workspace) == [("Machine silent", "firing")]
    assert await deliveries(migrated_url) == []


async def test_a_disk_rule_waits_for_its_minutes_and_a_rule_for_another_label_ignores_the_machine(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, app: FastAPI
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1", "role=web")
    narrowed = await client.post(
        f"{WORKSPACES}/{workspace}/alert-rules",
        headers=owner,
        json={
            "name": "db disk",
            "metric": "disk_percent",
            "threshold": 10,
            "for_minutes": 1,
            "selector": ["role=db"],
        },
    )
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    await sql(
        migrated_url,
        "INSERT INTO machine_metrics (machine_id, workspace_id, at, interval_seconds, disks) "
        f"VALUES ('{machine['machine_id']}', '{workspace}', now(), 30, "
        '\'[{"mount": "/", "used_percent": 95}]\'::jsonb)',
    )

    await evaluate(app)
    pending = await open_alerts(client, owner, workspace)
    await sql(migrated_url, "UPDATE alert_states SET pending_since = now() - interval '10 minutes'")
    await evaluate(app)

    assert narrowed.status_code == 201
    assert pending == [("Disk almost full", "pending")]
    assert await open_alerts(client, owner, workspace) == [("Disk almost full", "firing")]
