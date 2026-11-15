from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import dispatch, finish, forget_polls, poll, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import code, create, invoke
from tests.e2e.test_workspaces import WORKSPACES, organization, team_playbook

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

__all__ = ["forget_polls"]


async def named(
    client: httpx.AsyncClient, owner: dict[str, str], query: str
) -> tuple[list[str], int]:
    found = await client.get(f"{WORKSPACES}/{query}", headers=owner)
    assert found.status_code == 200, found.text
    return [item["name"] for item in found.json()["items"]], int(found.json()["total"])


async def test_the_playbook_filter_keeps_only_machines_that_ran_it_before_the_page_is_cut(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    forget_polls: Any,
) -> None:
    owner, workspace = await team(client, mailbox)
    wanted, wanted_version = await team_playbook(client, owner, workspace, private=True)
    other, other_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    idle = await ready_machine(client, token["token"], "a-idle")
    pulled = await ready_machine(client, token["token"], "b-pulled")
    applied = await ready_machine(client, token["token"], "c-applied")
    stale = await ready_machine(client, token["token"], "d-stale")
    elsewhere = await ready_machine(client, token["token"], "e-other")
    for machine, version in (
        (pulled, wanted_version),
        (stale, wanted_version),
        (elsewhere, other_version),
    ):
        pulling = await client.get(f"/pull/{version}", headers=bearer(machine["credential"]))
        assert pulling.status_code == 200
    await sql(
        migrated_url,
        "UPDATE pull_events SET pulled_at = now() - interval '31 days' "
        f"WHERE identity_key = 'host:{stale['machine_id']}'",
    )
    await dispatch(client, owner, wanted_version, machine_ids=[applied["machine_id"]])
    forget_polls()
    claimed = (await poll(client, applied["credential"])).json()
    await finish(client, applied["credential"], claimed, exit_code=0)
    assert idle["machine_id"]

    everything = await named(client, owner, f"{workspace}/machines")
    first = await named(client, owner, f"{workspace}/machines?playbook_id={wanted}&limit=1")
    second = await named(
        client, owner, f"{workspace}/machines?playbook_id={wanted}&limit=1&offset=1"
    )
    unrelated = await named(client, owner, f"{workspace}/machines?playbook_id={other}")
    foreign = await organization(client, owner)
    foreign_playbook, _ = await team_playbook(client, owner, foreign, private=True)
    crossed = await named(client, owner, f"{workspace}/machines?playbook_id={foreign_playbook}")
    await client.post(
        f"/api/v1/playbooks/{wanted}/delete", headers=owner, json={"confirm_title": "Nginx"}
    )
    gone = await named(client, owner, f"{workspace}/machines?playbook_id={wanted}")

    assert everything[0][0] == "a-idle"
    assert first == (["b-pulled"], 2)
    assert second == (["c-applied"], 2)
    assert unrelated == (["e-other"], 1)
    assert crossed == ([], 0)
    assert gone == ([], 0)


async def test_the_capability_filters_the_same_way_and_respects_the_playbook_list(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    forget_polls: Any,
) -> None:
    owner, workspace = await team(client, mailbox)
    wanted, wanted_version = await team_playbook(client, owner, workspace, private=True)
    other, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    await ready_machine(client, token["token"], "a-idle")
    pulled = await ready_machine(client, token["token"], "b-pulled")
    pulling = await client.get(f"/pull/{wanted_version}", headers=bearer(pulled["credential"]))
    assert pulling.status_code == 200
    open_key = (await create(client, owner, workspace))["secret"]
    listed = (await create(client, owner, workspace, playbook_ids=[other]))["secret"]

    filtered = await invoke(app, open_key, "list_machines", {"playbook_id": wanted, "limit": 1})
    refused = await invoke(app, listed, "list_machines", {"playbook_id": wanted})

    assert filtered.output is not None
    assert [machine["name"] for machine in filtered.output["machines"]] == ["b-pulled"]
    assert code(refused) == "out_of_scope"
