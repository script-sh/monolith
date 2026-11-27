"""Machine tokens, the pull audit and the Machines tab over HTTP (`MACHINES_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import bearer, new_token, sql
from tests.e2e.test_pull import PLAYBOOKS, package
from tests.e2e.test_workspaces import (
    WORKSPACES,
    invite_and_accept,
    organization,
    team_playbook,
    verified,
)

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

RUN = "status=ok&step=1&total=1&exit=0&seconds=3&os=ubuntu-24.04"


async def machine_token(
    client: httpx.AsyncClient, headers: dict[str, str], workspace_id: str, **body: Any
) -> dict[str, Any]:
    """`agent_labels` on unless a test says otherwise: most tests enrol machines with labels to
    select them, and only `test_fleet` is about who may set them."""
    created = await client.post(
        f"{WORKSPACES}/{workspace_id}/machine-tokens",
        headers=headers,
        json={"name": "prod-web-01", "agent_labels": True, **body},
    )
    assert created.status_code == 201, created.text
    token: dict[str, Any] = created.json()
    return token


async def pull_status(client: httpx.AsyncClient, version_id: str, token: str) -> int:
    return (await client.get(f"/pull/{version_id}", headers=bearer(token))).status_code


async def machines(
    client: httpx.AsyncClient, headers: dict[str, str], playbook_id: str
) -> list[dict[str, Any]]:
    listed = await client.get(f"{PLAYBOOKS}/{playbook_id}/machines", headers=headers)
    assert listed.status_code == 200, listed.text
    items: list[dict[str, Any]] = listed.json()["items"]
    return items


async def test_a_machine_token_opens_its_workspace_and_nothing_else(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    other = (await client.post(WORKSPACES, headers=owner, json={"name": "Other"})).json()["id"]
    _, version_id = await team_playbook(client, owner, team, private=True)
    mine = (await machine_token(client, owner, team))["token"]
    theirs = (await machine_token(client, owner, other))["token"]

    assert mine.startswith("ssmt_")
    assert await pull_status(client, version_id, mine) == 200
    assert await pull_status(client, version_id, theirs) == 404


async def test_a_scoped_token_opens_only_its_playbooks(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    chosen, chosen_version = await team_playbook(client, owner, team, private=True)
    _, other_version = await team_playbook(client, owner, team, private=True)
    token = await machine_token(client, owner, team, playbook_ids=[chosen])

    assert token["all_playbooks"] is False
    assert [playbook["id"] for playbook in token["playbooks"]] == [chosen]
    assert await pull_status(client, chosen_version, token["token"]) == 200
    assert await pull_status(client, other_version, token["token"]) == 404


async def test_revoked_and_expired_tokens_are_no_tokens(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    _, version_id = await team_playbook(client, owner, team, private=True)
    revoked = await machine_token(client, owner, team)
    expiring = await machine_token(client, owner, team, expires_in_days=1)

    gone = await client.delete(f"{WORKSPACES}/{team}/machine-tokens/{revoked['id']}", headers=owner)
    await sql(
        migrated_url,
        f"UPDATE machine_tokens SET expires_at = now() - interval '1 second' "
        f"WHERE id = {expiring['id']}",
    )

    assert gone.status_code == 204
    assert await pull_status(client, version_id, revoked["token"]) == 404
    assert await pull_status(client, version_id, expiring["token"]) == 404


async def test_a_deny_rule_beats_a_machine_token(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    token = (await machine_token(client, owner, team))["token"]
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules",
        headers=owner,
        json={"mode": "deny", "cidr": "0.0.0.0/0"},
    )

    assert await pull_status(client, version_id, token) == 404


async def test_moving_a_playbook_away_and_back_does_not_reopen_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """M5: the scope row goes with the move, so a round trip leaves the token without it."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    token = (await machine_token(client, owner, team, playbook_ids=[playbook_id]))["token"]
    personal = (await client.get(WORKSPACES, headers=owner)).json()["items"][0]["id"]

    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/move", headers=owner, json={"workspace_id": personal}
    )
    assert await pull_status(client, version_id, token) == 404
    await client.post(f"{PLAYBOOKS}/{playbook_id}/move", headers=owner, json={"workspace_id": team})

    assert await pull_status(client, version_id, token) == 404


async def test_only_an_admin_handles_machine_tokens(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    member = await verified(client, mailbox, "member@example.com", "member")
    team = await organization(client, owner)
    await invite_and_accept(
        client, mailbox, team, owner, member, email="member@example.com", role="editor"
    )
    existing = await machine_token(client, owner, team)

    path = f"{WORKSPACES}/{team}/machine-tokens"
    assert (await client.get(path, headers=member)).status_code == 403
    assert (await client.post(path, headers=member, json={"name": "x"})).status_code == 403
    assert (await client.delete(f"{path}/{existing['id']}", headers=member)).status_code == 403
    listed = (await client.get(path, headers=owner)).json()["items"]
    assert "token" not in listed[0]


async def test_a_playbook_outside_the_workspace_cannot_be_scoped(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    created = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={"title": "Mine", "os_target": "ubuntu", "steps": [package("nginx")]},
    )

    refused = await client.post(
        f"{WORKSPACES}/{team}/machine-tokens",
        headers=owner,
        json={"name": "web", "playbook_ids": [created.json()["id"]]},
    )

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "invalid_token_scope"


async def test_the_audit_counts_runs_not_link_checks_and_marks_a_304(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=False)

    first = await client.get(f"/pull/{version_id}")
    await client.head(f"/pull/{version_id}")
    again = await client.get(
        f"/pull/{version_id}", headers={"If-None-Match": first.headers["etag"]}
    )
    found = await machines(client, owner, playbook_id)
    timeline = await client.get(
        f"{PLAYBOOKS}/{playbook_id}/machines/timeline",
        headers=owner,
        params={"identity": found[0]["identity"]},
    )

    assert again.status_code == 304
    assert [(m["kind"], m["pulls"]) for m in found] == [("anonymous", 2)]
    assert [entry["cached"] for entry in timeline.json()["items"]] == [True, False]


async def test_a_stranger_on_a_public_playbook_leaves_only_their_network(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """M12-M13: a non-member's personal token grants nothing here, so it is recorded as
    nobody - by /24, not by account and not by address."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=False)
    token = (await new_token(client, stranger))["token"]

    assert await pull_status(client, version_id, token) == 200
    run = await client.post(f"/pull/{version_id}/runs?{RUN}", headers=bearer(token))
    found = await machines(client, owner, playbook_id)

    assert run.status_code == 204
    assert [(m["kind"], m["address"], m["username"]) for m in found] == [
        ("anonymous", "127.0.0.0/24", None)
    ]
    runs = (await client.get(f"{PLAYBOOKS}/{playbook_id}/runs", headers=owner)).json()["items"]
    assert runs[0]["client_ip"] == "127.0.0.0/24"


async def test_a_private_playbook_keeps_the_full_address(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules",
        headers=owner,
        json={"mode": "allow", "cidr": "127.0.0.0/8"},
    )

    assert (await client.get(f"/pull/{version_id}")).status_code == 200
    found = await machines(client, owner, playbook_id)

    assert [(m["kind"], m["address"]) for m in found] == [("anonymous", "127.0.0.1")]


async def test_one_machine_is_one_row_with_its_pulls_and_runs(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    token = (await machine_token(client, owner, team))["token"]

    await client.get(f"/pull/{version_id}", headers=bearer(token))
    await client.post(f"/pull/{version_id}/runs?{RUN}", headers=bearer(token))
    await client.get(f"/pull/{version_id}", headers=bearer(token))
    found = await machines(client, owner, playbook_id)
    timeline = await client.get(
        f"{PLAYBOOKS}/{playbook_id}/machines/timeline",
        headers=owner,
        params={"identity": found[0]["identity"]},
    )

    assert len(found) == 1
    machine = found[0]
    assert (machine["kind"], machine["token_name"], machine["pulls"]) == (
        "machine",
        "prod-web-01",
        2,
    )
    assert machine["last_run"]["status"] == "ok"
    assert machine["last_run"]["os"] == "ubuntu-24.04"
    assert [entry["type"] for entry in timeline.json()["items"]] == ["pull", "run", "pull"]


async def test_a_members_token_shows_who_pulled(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    token = await new_token(client, owner)

    await client.get(f"/pull/{version_id}", headers=bearer(token["token"]))
    found = await machines(client, owner, playbook_id)

    assert [(m["kind"], m["username"], m["address"]) for m in found] == [
        ("member", "owner", "127.0.0.1")
    ]


async def test_a_stranger_sees_no_machines(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    team = await organization(client, owner)
    playbook_id, _ = await team_playbook(client, owner, team, private=False)

    listed = await client.get(f"{PLAYBOOKS}/{playbook_id}/machines", headers=stranger)

    assert listed.status_code == 403


async def test_the_script_is_served_while_the_audit_is_down(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    """M11: bookkeeping never costs somebody the script they are waiting on."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    _, version_id = await team_playbook(client, owner, team, private=False)

    await sql(migrated_url, "ALTER TABLE pull_events RENAME TO pull_events_away")
    try:
        served = await client.get(f"/pull/{version_id}")
    finally:
        await sql(migrated_url, "ALTER TABLE pull_events_away RENAME TO pull_events")

    assert served.status_code == 200
    assert served.text.startswith("#!")
