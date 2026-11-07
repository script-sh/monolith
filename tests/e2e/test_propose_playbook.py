from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_change_requests import (
    REFUSED_STEP,
    approve,
    opened,
    proposer,
    request_row,
    roll,
)
from tests.e2e.test_fleet import team
from tests.e2e.test_four_eyes import decide, two_admins
from tests.e2e.test_machine_jobs import ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import invoke
from tests.e2e.test_policies import set_policy
from tests.e2e.test_pull import PLAYBOOKS, package
from tests.e2e.test_workspaces import WORKSPACES, team_playbook

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from src.app.application.capabilities.pipeline import CallResult
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

REQUESTS = "/api/v1/change-requests"


async def propose(app: FastAPI, key: str, *steps: dict[str, Any], **extra: Any) -> CallResult:
    return await invoke(
        app,
        key,
        "propose_playbook",
        {
            "title": "Web server",
            "steps": list(steps) or [package("nginx")],
            "rationale": "the web role needs nginx",
            **extra,
        },
    )


async def subscribe(client: httpx.AsyncClient, owner: dict[str, str], workspace: str) -> None:
    made = await client.post(
        f"{WORKSPACES}/{workspace}/channels",
        headers=owner,
        json={
            "kind": "email",
            "target": "owner@example.com",
            "events": ["change_request.opened", "change_request.decided"],
        },
    )
    assert made.status_code == 201, made.text


async def outbox(migrated_url: str) -> list[dict[str, Any]]:
    rows = await sql(
        migrated_url,
        "SELECT event, payload FROM notifications WHERE event LIKE 'change_request.%' ORDER BY id",
    )
    return [{"event": str(event), **dict(payload)} for event, payload in rows]  # type: ignore[call-overload]


async def test_a_proposal_is_checked_at_open_and_a_bounded_operator_cannot_create(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace, limits={"open_change_requests": 1})
    bounded = await proposer(client, owner, workspace, playbook_ids=[playbook])
    await set_policy(client, owner, workspace, denylist=[{"kind": "package", "value": "telnet"}])

    gated = await propose(app, made["secret"], REFUSED_STEP)
    banned = await propose(app, made["secret"], package("telnet"))
    blank = await propose(app, made["secret"], title="   ")
    narrow = await propose(app, bounded["secret"])
    first = await propose(app, made["secret"])
    second = await propose(app, made["secret"], package("curl"))
    change = await invoke(
        app,
        made["secret"],
        "open_change_request",
        {
            "playbook_id": playbook,
            "steps": [package("nginx"), package("jq")],
            "rationale": "r",
            "supersedes": opened(first),
        },
    )
    stored = await sql(migrated_url, "SELECT count(*) FROM change_requests WHERE kind = 'create'")

    assert gated.error is not None
    assert (gated.error["code"], gated.error["reason"]) == ("invalid_input", "gate_failed")
    assert banned.error is not None
    assert banned.error["reason"] == "policy_violation"
    assert blank.error is not None
    assert (blank.error["code"], blank.error["reason"]) == ("invalid_input", "invalid_title")
    assert narrow.error is not None
    assert (narrow.error["code"], narrow.error["bound"]) == ("out_of_scope", "playbook_ids")
    assert second.error is not None
    assert second.error["bound"] == "open_change_requests"
    assert change.error is not None
    assert change.error["reason"] == "not_supersedable"
    assert stored == [(1,)]


async def test_approval_creates_a_private_playbook_in_the_requests_workspace_once(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    await subscribe(client, owner, workspace)
    made = await proposer(client, owner, workspace)
    request_id = opened(await propose(app, made["secret"], package("nginx"), package("curl")))
    pending = await request_row(client, owner, request_id)
    listed = (await client.get(f"{WORKSPACES}/{workspace}/change-requests", headers=owner)).json()

    answers = await asyncio.gather(
        approve(client, owner, request_id), approve(client, owner, request_id)
    )
    approved = await request_row(client, owner, request_id)
    playbook = (await client.get(f"{PLAYBOOKS}/{approved['playbook_id']}", headers=owner)).json()
    count = await sql(migrated_url, "SELECT count(*) FROM playbooks WHERE title = 'Web server'")
    events = await outbox(migrated_url)

    assert (pending["kind"], pending["playbook_id"], pending["base_steps"]) == (
        "create",
        None,
        None,
    )
    assert pending["playbook_title"] == "Web server"
    assert [len(step) > 0 for step in pending["proposed_steps"]] == [True, True]
    assert listed["items"][0]["title"] == "Web server"
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    assert count == [(1,)]
    assert playbook["workspace_id"] == workspace
    assert playbook["visibility"] == "private"
    assert playbook["current_version"]["version_number"] == 1
    assert [step["payload"]["name"] for step in playbook["current_version"]["steps"]] == [
        "nginx",
        "curl",
    ]
    assert approved["version_id"] == playbook["current_version"]["id"]
    assert [event["event"] for event in events] == [
        "change_request.opened",
        "change_request.decided",
    ]
    assert (events[0]["kind"], events[0]["playbook_id"], events[0]["title"]) == (
        "create",
        None,
        "Web server",
    )
    assert events[1]["playbook_id"] == approved["playbook_id"]


async def test_a_rejected_create_leaves_nothing_and_a_gate_failure_at_approval_keeps_it_pending(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    await subscribe(client, owner, workspace)
    made = await proposer(client, owner, workspace)
    rejected_id = opened(await propose(app, made["secret"]))
    held_id = opened(await propose(app, made["secret"], package("telnet"), title="Telnet"))
    await set_policy(client, owner, workspace, denylist=[{"kind": "package", "value": "telnet"}])

    rejected = await client.post(f"{REQUESTS}/{rejected_id}/reject", headers=owner, json={})
    held = await approve(client, owner, held_id)
    still = await request_row(client, owner, held_id)
    playbooks = await sql(
        migrated_url, f"SELECT count(*) FROM playbooks WHERE workspace_id = '{workspace}'"
    )
    decided = [event for event in await outbox(migrated_url) if event["event"].endswith("decided")]

    assert rejected.json()["state"] == "rejected"
    assert rejected.json()["playbook_id"] is None
    assert held.status_code == 422
    assert held.json()["error"]["code"] == "policy_violation"
    assert (still["state"], still["playbook_id"]) == ("pending", None)
    assert playbooks == [(0,)]
    assert [(event["kind"], event["playbook_id"]) for event in decided] == [("create", None)]


async def test_a_create_rolls_out_after_approval_and_waits_for_a_second_admin(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, admin, workspace = await two_admins(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    request_id = opened(
        await propose(app, made["secret"], rollout={"machine_ids": [machine["machine_id"]]})
    )

    approved = await approve(client, owner, request_id)
    await roll(app, migrated_url)
    waiting = await request_row(client, owner, request_id)
    await decide(client, admin, approved.json()["version_id"], "approve")
    await roll(app, migrated_url)
    rolled = await request_row(client, owner, request_id)

    assert waiting["rollout_state"] == "waiting"
    assert rolled["rollout_state"] == "dispatched"
    assert [job["machine_name"] for job in rolled["jobs"]] == ["web-1"]


async def test_the_check_refuses_a_change_without_a_playbook(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    await proposer(client, owner, workspace)
    with pytest.raises(Exception, match="ck_change_requests_kind_target"):
        await sql(
            migrated_url,
            "INSERT INTO change_requests (id, workspace_id, operator_id, steps, rationale, state, "
            "rollout_state, kind) SELECT gen_random_uuid(), "
            f"'{workspace}', id, '{{}}', 'r', 'pending', 'none', 'change' FROM operators LIMIT 1",
        )


async def test_a_create_never_supersedes_a_change_and_old_requests_read_change(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)
    change_id = opened(
        await invoke(
            app,
            made["secret"],
            "open_change_request",
            {"playbook_id": playbook, "steps": [package("nginx"), package("jq")], "rationale": "r"},
        )
    )

    taken = await propose(app, made["secret"], supersedes=change_id)
    change = await request_row(client, owner, change_id)

    assert taken.error is not None
    assert taken.error["reason"] == "not_supersedable"
    assert (change["kind"], change["state"], change["title"]) == ("change", "pending", None)
