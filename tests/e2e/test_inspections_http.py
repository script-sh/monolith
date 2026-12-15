"""Inspections over HTTP: asked by an editor, answered by the agent, read by whoever may
(`MACHINE_INSIGHT_PLAN` 11.2)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import finish, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_versionless_jobs import beat, claim
from tests.e2e.test_workspaces import invite_and_accept, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

CAPABLE = ["inspect", "reboot"]


async def asked(
    client: httpx.AsyncClient,
    who: dict[str, str],
    machine: dict[str, Any],
    inspection: str,
    **params: Any,
) -> httpx.Response:
    return await client.post(
        f"/api/v1/machines/{machine['machine_id']}/inspections",
        headers=who,
        json={"inspection": inspection, "params": params},
    )


async def test_an_editor_asks_the_agent_answers_and_a_viewer_reads_a_process_list_but_not_a_log(
    client: httpx.AsyncClient, mailbox: Mailbox, redis_endpoint: tuple[str, int]
) -> None:
    owner, workspace = await team(client, mailbox)
    members: dict[str, dict[str, str]] = {}
    for role in ("editor", "viewer"):
        members[role] = await verified(client, mailbox, f"{role}@example.com", role)
        await invite_and_accept(
            client, mailbox, workspace, owner, members[role], email=f"{role}@example.com", role=role
        )
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    await beat(client, redis_endpoint, machine, CAPABLE, "boot-1")

    by_viewer = await asked(client, members["viewer"], machine, "top_processes")
    top = await asked(client, members["editor"], machine, "top_processes", limit=3)
    waiting = await client.get(f"/api/v1/inspections/{top.json()['job_id']}", headers=owner)
    claimed = (await claim(client, redis_endpoint, machine)).json()
    answered = await finish(
        client, machine["credential"], claimed, exit_code=0, result={"processes": [{"pid": 1}]}
    )
    read = await client.get(
        f"/api/v1/inspections/{top.json()['job_id']}", headers=members["viewer"]
    )
    log = await asked(client, members["editor"], machine, "service_log", unit="nginx")
    log_claim = (await claim(client, redis_endpoint, machine)).json()
    await finish(client, machine["credential"], log_claim, exit_code=0, result={"lines": []})
    log_id = log.json()["job_id"]
    own = await client.get(f"/api/v1/inspections/{log_id}", headers=members["editor"])
    admin = await client.get(f"/api/v1/inspections/{log_id}", headers=owner)
    stranger = await client.get(f"/api/v1/inspections/{log_id}", headers=members["viewer"])

    assert by_viewer.status_code == 403
    assert top.status_code == 201, top.text
    assert waiting.json()["job"]["state"] == "queued" and waiting.json()["result"] is None
    assert waiting.json()["job"]["params"] == {
        "inspection": "top_processes",
        "limit": 3,
        "sort": "cpu",
    }
    assert answered.status_code == 204
    assert read.status_code == 200 and read.json()["result"] == {"processes": [{"pid": 1}]}
    assert read.json()["job"]["version_id"] is None and read.json()["result_expired"] is False
    assert own.json()["result"] == {"lines": []} and admin.json()["result"] == {"lines": []}
    assert stranger.status_code == 403


async def test_a_request_the_machine_cannot_or_should_not_take_is_refused_before_anything_is_queued(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    redis_endpoint: tuple[str, int],
    migrated_url: str,
) -> None:
    from tests.e2e.test_access_tokens import sql

    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    old = await ready_machine(client, token["token"], "old-1")
    new = await ready_machine(client, token["token"], "new-1")
    await beat(client, redis_endpoint, new, CAPABLE, "boot-1")

    too_old = await asked(client, owner, old, "top_processes")
    unknown_unit = await asked(client, owner, new, "service_log", unit="apache2")
    option_unit = await asked(client, owner, new, "service_log", unit="--vacuum-size=1")
    bad_path = await asked(client, owner, new, "disk_usage", path="/etc/../root")
    not_listed = await client.post(
        f"/api/v1/machines/{new['machine_id']}/inspections",
        headers=owner,
        json={"inspection": "reverse_shell"},
    )
    queued = await sql(migrated_url, "SELECT count(*) FROM jobs")

    assert too_old.status_code == 409 and too_old.json()["error"]["code"] == "agent_too_old"
    assert unknown_unit.status_code == 422 and option_unit.status_code == 422
    assert bad_path.status_code == 422 and not_listed.status_code == 422
    assert queued == [(0,)]


async def test_the_seventh_inspection_in_a_minute_is_throttled(
    client: httpx.AsyncClient, mailbox: Mailbox, redis_endpoint: tuple[str, int]
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    await beat(client, redis_endpoint, machine, CAPABLE, "boot-1")

    answers = [(await asked(client, owner, machine, "top_processes")).status_code for _ in range(7)]

    assert answers == [201] * 6 + [429]


async def test_the_service_map_joins_what_two_machines_said_about_each_other(
    client: httpx.AsyncClient, mailbox: Mailbox, redis_endpoint: tuple[str, int]
) -> None:
    owner, workspace = await team(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    token = await machine_token(client, owner, workspace)
    web = await ready_machine(client, token["token"], "web-1")
    db = await ready_machine(client, token["token"], "db-1")
    for machine, boot in ((web, "boot-1"), (db, "boot-2")):
        await beat(client, redis_endpoint, machine, CAPABLE, boot)
    base = f"/api/v1/workspaces/{workspace}/fleet/topology"

    by_viewer = await client.post(f"{base}/refresh", headers=viewer)
    empty = await client.get(base, headers=viewer)
    refreshed = await client.post(f"{base}/refresh", headers=owner)
    answers = {
        web["machine_id"]: {
            "addresses": ["10.0.0.5"],
            "listening": [],
            "incoming": [],
            "outgoing": [{"peer": "10.0.0.9", "port": 5432, "count": 3}],
        },
        db["machine_id"]: {
            "addresses": ["10.0.0.9"],
            "listening": [5432],
            "outgoing": [],
            "incoming": [
                {"peer": "10.0.0.5", "port": 5432, "count": 3},
                {"peer": "8.8.4.4", "port": 5432, "count": 1},
            ],
        },
    }
    for machine in (web, db):
        claimed = (await claim(client, redis_endpoint, machine)).json()
        await finish(
            client,
            machine["credential"],
            claimed,
            exit_code=0,
            result=answers[machine["machine_id"]],
        )
    read = await client.get(base, headers=viewer)

    assert by_viewer.status_code == 403
    assert (
        empty.status_code == 200 and empty.json()["observed"] == 0 and empty.json()["edges"] == []
    )
    assert refreshed.status_code == 202 and refreshed.json() == {"requested": 2}
    body = read.json()
    names = {node["id"]: node["label"] for node in body["nodes"]}
    drawn = {
        (names[edge["source"]], names[edge["target"]], edge["port"], edge["count"])
        for edge in body["edges"]
    }
    assert body["observed"] == 2 and body["total"] == 2
    assert drawn == {("web-1", "db-1", 5432, 3), ("internet :5432", "db-1", 5432, 1)}
