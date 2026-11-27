"""Four-eyes approval over HTTP (`FOUR_EYES_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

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

VERSIONS = "/api/v1/versions"


async def four_eyes(
    client: httpx.AsyncClient, headers: dict[str, str], team: str, *, on: bool
) -> httpx.Response:
    return await client.put(
        f"{WORKSPACES}/{team}/policy",
        headers=headers,
        json={"denylist": [], "analysis_gate": "off", "four_eyes": on},
    )


async def two_admins(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> tuple[dict[str, str], dict[str, str], str]:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    admin = await verified(client, mailbox, "second@example.com", "second")
    team = await organization(client, owner)
    await invite_and_accept(
        client, mailbox, team, owner, admin, email="second@example.com", role="admin"
    )
    assert (await four_eyes(client, owner, team, on=True)).status_code == 200
    return owner, admin, team


async def decide(
    client: httpx.AsyncClient, headers: dict[str, str], version_id: str, decision: str
) -> httpx.Response:
    return await client.post(
        f"{VERSIONS}/{version_id}/approval",
        headers=headers,
        json={"decision": decision, "reason": "checked"},
    )


async def mint(
    client: httpx.AsyncClient, headers: dict[str, str], playbook_id: str, name: str
) -> str:
    minted = await client.post(
        f"{PLAYBOOKS}/{playbook_id}/versions", headers=headers, json={"steps": [package(name)]}
    )
    assert minted.status_code == 201, minted.text
    version_id: str = minted.json()["id"]
    return version_id


async def test_four_eyes_needs_two_admins_and_keeps_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    admin = await verified(client, mailbox, "second@example.com", "second")
    team = await organization(client, owner)

    alone = await four_eyes(client, owner, team, on=True)
    assert alone.status_code == 409
    assert alone.json()["error"]["code"] == "four_eyes_quorum"

    await invite_and_accept(
        client, mailbox, team, owner, admin, email="second@example.com", role="admin"
    )
    assert (await four_eyes(client, owner, team, on=True)).status_code == 200

    admin_id = (await client.get("/api/v1/users/me", headers=admin)).json()["id"]
    demoted = await client.patch(
        f"{WORKSPACES}/{team}/members/{admin_id}", headers=owner, json={"role": "editor"}
    )
    left = await client.delete(f"{WORKSPACES}/{team}/members/{admin_id}", headers=admin)
    assert (demoted.status_code, left.status_code) == (409, 409)


async def test_a_waiting_version_is_approved_by_somebody_else_and_then_served(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, admin, team = await two_admins(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)

    waiting = await client.get(f"/pull/{version_id}")
    assert (waiting.status_code, waiting.text) == (
        404,
        "# script.sh: this version is awaiting approval by an admin.\n",
    )
    own = await decide(client, owner, version_id, "approve")
    assert (own.status_code, own.json()["error"]["code"]) == (403, "own_version")
    state = (await client.get(f"{VERSIONS}/{version_id}/approval", headers=admin)).json()
    assert (state["state"], state["requested_by"], state["can_decide"], state["signed"]) == (
        "pending",
        "owner",
        True,
        False,
    )

    assert (await decide(client, admin, version_id, "approve")).status_code == 204
    assert (await client.get(f"/pull/{version_id}")).status_code == 200
    again = await decide(client, admin, version_id, "reject")
    assert again.json()["error"]["code"] == "version_signed"


async def test_an_editor_cannot_decide(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner, _, team = await two_admins(client, mailbox)
    editor = await verified(client, mailbox, "editor@example.com", "editor")
    await invite_and_accept(
        client, mailbox, team, owner, editor, email="editor@example.com", role="editor"
    )
    _, version_id = await team_playbook(client, owner, team, private=False)

    assert (await decide(client, editor, version_id, "approve")).status_code == 403


async def test_a_rejection_outlives_four_eyes_and_waiting_does_not(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """F7: turning it off serves what waits; what was rejected stays unserved."""
    owner, admin, team = await two_admins(client, mailbox)
    rejected_playbook, rejected = await team_playbook(client, owner, team, private=False)
    _, waiting = await team_playbook(client, owner, team, private=False)
    await decide(client, admin, rejected, "reject")
    assert (await client.get(f"/pull/{rejected}")).status_code == 410

    await four_eyes(client, owner, team, on=False)

    assert (await client.get(f"/pull/{rejected}")).status_code == 410
    assert (await client.get(f"/pull/{waiting}")).status_code == 200
    assert rejected_playbook


async def test_the_latest_link_stays_on_the_last_approved_version(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, admin, team = await two_admins(client, mailbox)
    playbook_id, first = await team_playbook(client, owner, team, private=False)
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=owner, json={"latest_link_enabled": True}
    )
    assert (await client.get(f"/pull/{playbook_id}")).status_code == 404

    await decide(client, admin, first, "approve")
    approved = (await client.get(f"/pull/{playbook_id}")).text
    second = await mint(client, owner, playbook_id, "curl")

    assert (await client.get(f"/pull/{playbook_id}")).text == approved
    await decide(client, admin, second, "approve")
    assert (await client.get(f"/pull/{playbook_id}")).text != approved


async def test_a_stranger_to_a_waiting_private_version_sees_the_plain_404(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, team = await two_admins(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=True)

    refused = await client.get(f"/pull/{version_id}")

    assert refused.text == "# script.sh: no script at this address.\n"


async def test_the_pending_list_and_the_activity_log(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, admin, team = await two_admins(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)

    pending = (await client.get(f"{WORKSPACES}/{team}/approvals", headers=admin)).json()["items"]
    await decide(client, admin, version_id, "reject")
    log = (await client.get(f"{WORKSPACES}/{team}/activity", headers=owner)).json()["items"]

    assert [item["version_id"] for item in pending] == [version_id]
    assert log[0]["action"] == "version.rejected"
    assert log[0]["details"]["reason"] == "checked"
