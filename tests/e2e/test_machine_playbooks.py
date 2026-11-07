from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import bearer, new_token, sql
from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import dispatch, finish, forget_polls, poll, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_pull import PLAYBOOKS, package
from tests.e2e.test_workspaces import WORKSPACES, team_playbook

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

__all__ = ["forget_polls"]


async def listed(client: httpx.AsyncClient, owner: dict[str, str], workspace: str) -> Any:
    found = await client.get(f"{WORKSPACES}/{workspace}/machines", headers=owner)
    assert found.status_code == 200, found.text
    return {item["name"]: item["playbooks"] for item in found.json()["items"]}


async def test_a_machine_lists_what_it_fetched_and_ran_newest_first_and_whether_it_is_current(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    fetched, fetched_version = await team_playbook(client, owner, workspace, private=True)
    applied, applied_version = await team_playbook(client, owner, workspace, private=True)
    deleted, deleted_version = await team_playbook(client, owner, workspace, private=True)
    old, old_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    other = await ready_machine(client, token["token"], "web-2")
    credential = bearer(machine["credential"])

    for version in (fetched_version, deleted_version, old_version):
        assert (await client.get(f"/pull/{version}", headers=credential)).status_code == 200
    person = await new_token(client, owner)
    await client.get(f"/pull/{applied_version}", headers=bearer(person["token"]))
    await dispatch(client, owner, applied_version, machine_ids=[machine["machine_id"]])
    forget_polls()
    claimed = (await poll(client, machine["credential"])).json()
    await finish(client, machine["credential"], claimed, exit_code=0)
    await client.post(
        f"{PLAYBOOKS}/{fetched}/versions", headers=owner, json={"steps": [package("jq")]}
    )
    await client.post(
        f"{PLAYBOOKS}/{deleted}/delete", headers=owner, json={"confirm_title": "Nginx"}
    )
    await sql(
        migrated_url,
        "UPDATE pull_events SET pulled_at = now() - interval '31 days' "
        f"WHERE playbook_id = '{old}'",
    )

    machines = await listed(client, owner, workspace)

    rows = machines["web-1"]
    assert [(row["playbook_id"], row["via"]) for row in rows] == [
        (applied, "apply"),
        (fetched, "pull"),
    ]
    assert [row["current"] for row in rows] == [True, False]
    assert rows[1]["version_id"] == fetched_version
    assert machines["web-2"] == []
    assert other["machine_id"] != machine["machine_id"]


async def test_a_check_or_a_cancelled_apply_puts_nothing_on_a_machine(
    client: httpx.AsyncClient, mailbox: Mailbox, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    _, checked_version = await team_playbook(client, owner, workspace, private=True)
    _, cancelled_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    target = {"machine_ids": [machine["machine_id"]]}
    await dispatch(client, owner, checked_version, kind="check", **target)
    forget_polls()
    claimed = (await poll(client, machine["credential"])).json()
    await finish(client, machine["credential"], claimed, exit_code=0)
    queued = (await dispatch(client, owner, cancelled_version, **target)).json()
    await client.post(f"/api/v1/jobs/{queued['jobs'][0]['id']}/cancel", headers=owner)

    machines = await listed(client, owner, workspace)

    assert machines["web-1"] == []
