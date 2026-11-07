from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machine_jobs import dispatch, finish, forget_polls, poll, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import code, create, invoke
from tests.e2e.test_pull import PLAYBOOKS
from tests.e2e.test_workspaces import organization, team_playbook

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

__all__ = ["forget_polls"]


async def test_every_id_input_answers_not_found_elsewhere_and_out_of_scope_outside_the_list(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    other_workspace = await organization(client, owner)
    chosen, chosen_version = await team_playbook(client, owner, workspace, private=True)
    outside, outside_version = await team_playbook(client, owner, workspace, private=True)
    _, foreign_version = await team_playbook(client, owner, other_workspace, private=True)
    deleted, deleted_version = await team_playbook(client, owner, workspace, private=True)
    made = await create(client, owner, workspace, playbook_ids=[chosen, deleted])
    key = made["secret"]
    await client.post(
        f"{PLAYBOOKS}/{deleted}/delete", headers=owner, json={"confirm_title": "Nginx"}
    )

    inside = await invoke(app, key, "get_version", {"version_id": chosen_version})
    answers = {
        name: (
            code(await invoke(app, key, name, {"version_id": outside_version})),
            code(await invoke(app, key, name, {"version_id": foreign_version})),
        )
        for name in ("get_version", "get_analysis")
    }
    for name in (
        "list_versions",
        "get_playbook_stats",
        "list_playbook_machines",
        "list_vulnerabilities",
    ):
        answers[name] = (code(await invoke(app, key, name, {"playbook_id": outside})), None)
    gone = await invoke(app, key, "get_version", {"version_id": deleted_version})

    assert inside.output is not None
    assert (inside.output["approval"], inside.output["held"], inside.output["current"]) == (
        "none",
        None,
        True,
    )
    assert inside.output["steps"][0]["payload"]["name"] == "nginx"
    assert answers["get_version"] == ("out_of_scope", "not_found")
    assert answers["get_analysis"] == ("out_of_scope", "not_found")
    for name in (
        "list_versions",
        "get_playbook_stats",
        "list_playbook_machines",
        "list_vulnerabilities",
    ):
        assert answers[name][0] == "out_of_scope", name
    assert code(gone) == "not_found"


async def test_a_moved_playbook_shows_no_machine_of_the_workspace_it_left(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    target = await organization(client, owner)
    playbook, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-a")
    await client.get(f"/pull/{version}", headers=bearer(machine["credential"]))
    moved = await client.post(
        f"{PLAYBOOKS}/{playbook}/move", headers=owner, json={"workspace_id": target}
    )
    assert moved.status_code == 200, moved.text
    made = await create(client, owner, target)

    machines = await invoke(
        app, made["secret"], "list_playbook_machines", {"playbook_id": playbook}
    )
    vulnerable = await invoke(
        app, made["secret"], "list_vulnerabilities", {"playbook_id": playbook}
    )

    assert machines.output == {"machines": []}
    assert vulnerable.output == {"machines": []}


async def test_an_enrolled_host_is_listed_past_two_hundred_other_fetchers(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, version = await team_playbook(client, owner, workspace, private=False)
    await client.get(f"/pull/{version}")
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-host")
    await sql(
        migrated_url,
        "UPDATE pull_events SET pulled_at = pulled_at - interval '1 hour' "
        f"WHERE playbook_id = '{playbook}'",
    )
    await client.get(f"/pull/{version}", headers=bearer(machine["credential"]))
    await sql(
        migrated_url,
        "INSERT INTO pull_events "
        "(playbook_id, version_id, pulled_at, kind, identity_key, client_ip, cached) "
        "SELECT e.playbook_id, e.version_id, now(), e.kind, e.identity_key || '-' || g, "
        "e.client_ip, e.cached "
        "FROM pull_events e, generate_series(1, 201) g "
        f"WHERE e.playbook_id = '{playbook}' AND e.identity_key NOT LIKE 'host:%'",
    )
    made = await create(client, owner, workspace)

    listed = await invoke(app, made["secret"], "list_playbook_machines", {"playbook_id": playbook})

    assert listed.output is not None
    assert [item["name"] for item in listed.output["machines"]] == ["web-host"]
    assert set(listed.output["machines"][0]) == {
        "machine_id",
        "name",
        "pulls",
        "last_pull",
        "last_run",
    }


async def test_jobs_are_filtered_before_the_page_and_a_job_outside_the_bounds_is_out_of_scope(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, version = await team_playbook(client, owner, workspace, private=True)
    other, other_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    prod = await ready_machine(client, token["token"], "web-prod", "env=prod")
    dev = await ready_machine(client, token["token"], "web-dev", "env=dev")
    prod_job = (await dispatch(client, owner, version, machine_ids=[prod["machine_id"]])).json()
    forget_polls()
    claimed = (await poll(client, prod["credential"])).json()
    await finish(client, prod["credential"], claimed, exit_code=0, log="secret output\n")
    for _ in range(3):
        await dispatch(client, owner, version, kind="check", machine_ids=[dev["machine_id"]])
    await dispatch(client, owner, other_version, machine_ids=[prod["machine_id"]])
    made = await create(client, owner, workspace, selector="env=prod", playbook_ids=[playbook])
    key = made["secret"]
    dev_job = (await client.get(f"/api/v1/machines/{dev['machine_id']}/jobs", headers=owner)).json()

    newest = await invoke(app, key, "list_jobs", {"limit": 1})
    checks = await invoke(app, key, "list_jobs", {"kind": "check"})
    one = await invoke(app, key, "get_job", {"job_id": prod_job["jobs"][0]["id"]})
    off_selector = await invoke(app, key, "get_job", {"job_id": dev_job["items"][0]["id"]})
    other_jobs = (await client.get(f"{PLAYBOOKS}/{other}/jobs", headers=owner)).json()
    off_list = await invoke(app, key, "get_job", {"job_id": other_jobs["items"][0]["id"]})

    assert newest.output is not None
    assert [job["machine_name"] for job in newest.output["jobs"]] == ["web-prod"]
    assert newest.output["jobs"][0]["playbook_id"] == playbook
    assert checks.output == {"jobs": []}
    assert one.output is not None
    assert one.output["requested_by"] == "person"
    assert "log" not in one.output
    assert "secret output" not in str(one.output)
    assert code(off_selector) == "out_of_scope"
    assert code(off_list) == "out_of_scope"


async def test_stats_refuse_an_unknown_zone_and_count_what_the_rest_api_counts(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, version = await team_playbook(client, owner, workspace, private=False)
    for _ in range(3):
        await client.get(f"/pull/{version}")
    made = await create(client, owner, workspace)

    unknown = await invoke(
        app, made["secret"], "get_playbook_stats", {"playbook_id": playbook, "tz": "Mars/Base"}
    )
    stats = await invoke(app, made["secret"], "get_playbook_stats", {"playbook_id": playbook})
    rest = (await client.get(f"{PLAYBOOKS}/{playbook}/stats?days=30&tz=UTC", headers=owner)).json()

    assert code(unknown) == "invalid_input"
    assert stats.output is not None
    assert stats.output["current"]["fetches"] == rest["current"]["fetches"] == 3
    assert stats.output["current"]["identities"] == rest["current"]["identities"]


async def test_machines_list_their_playbooks_within_the_operators_list(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    chosen, chosen_version = await team_playbook(client, owner, workspace, private=True)
    _, hidden_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")
    for version in (chosen_version, hidden_version):
        await client.get(f"/pull/{version}", headers=bearer(machine["credential"]))
    made = await create(client, owner, workspace, playbook_ids=[chosen])

    listed = await invoke(app, made["secret"], "list_machines")
    one = await invoke(app, made["secret"], "get_machine", {"machine_id": machine["machine_id"]})
    modules = await invoke(app, made["secret"], "list_modules")

    assert listed.output is not None
    assert [row["playbook_id"] for row in listed.output["machines"][0]["playbooks"]] == [chosen]
    assert one.output is not None
    assert [row["playbook_id"] for row in one.output["machine"]["playbooks"]] == [chosen]
    assert modules.output is not None
    assert "package" in {module["name"] for module in modules.output["modules"]}
