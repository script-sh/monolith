"""Organisations over HTTP (`WORKSPACES_SPEC.md`): an invitation turns a stranger into a member,
membership is what opens a private playbook to a token, and losing it closes the playbook on the
very next pull."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import AUTH
from tests.e2e.test_access_tokens import bearer, new_token
from tests.e2e.test_pull import PLAYBOOKS, package, sign_in

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

WORKSPACES = "/api/v1/workspaces"
INVITATIONS = "/api/v1/invitations"


async def verified(
    client: httpx.AsyncClient, mailbox: Mailbox, email: str, username: str
) -> dict[str, str]:
    headers = await sign_in(client, email=email, username=username)
    await client.post(f"{AUTH}/verify-email/request", headers=headers)
    confirmed = await client.post(
        f"{AUTH}/verify-email/confirm", json={"token": mailbox.last_token()}
    )
    assert confirmed.status_code in {200, 204}, confirmed.text
    return headers


async def organization(client: httpx.AsyncClient, owner: dict[str, str]) -> str:
    created = await client.post(WORKSPACES, headers=owner, json={"name": "Acme"})
    assert created.status_code == 201, created.text
    workspace_id: str = created.json()["id"]
    return workspace_id


async def invite_and_accept(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    workspace_id: str,
    owner: dict[str, str],
    member: dict[str, str],
    *,
    email: str,
    role: str,
) -> None:
    sent = await client.post(
        f"{WORKSPACES}/{workspace_id}/invitations",
        headers=owner,
        json={"email": email, "role": role},
    )
    assert sent.status_code == 201, sent.text
    accepted = await client.post(
        f"{INVITATIONS}/accept", headers=member, json={"token": mailbox.last_token()}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["role"] == role


async def team_playbook(
    client: httpx.AsyncClient, headers: dict[str, str], workspace_id: str, *, private: bool
) -> tuple[str, str]:
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={
            "title": "Nginx",
            "os_target": "ubuntu",
            "steps": [package("nginx")],
            "workspace_id": workspace_id,
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["workspace_id"] == workspace_id
    if private:
        changed = await client.patch(
            f"{PLAYBOOKS}/{body['id']}/access", headers=headers, json={"visibility": "private"}
        )
        assert changed.status_code == 200, changed.text
    return body["id"], body["current_version"]["id"]


async def member_id(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    me = await client.get("/api/v1/users/me", headers=headers)
    identifier: int = me.json()["id"]
    return identifier


async def test_a_member_token_pulls_until_the_member_is_removed(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    member = await verified(client, mailbox, "member@example.com", "member")
    team = await organization(client, owner)
    _, version_id = await team_playbook(client, owner, team, private=True)
    token = (await new_token(client, member))["token"]

    assert (await client.get(f"/pull/{version_id}", headers=bearer(token))).status_code == 404

    await invite_and_accept(
        client, mailbox, team, owner, member, email="member@example.com", role="viewer"
    )
    assert (await client.get(f"/pull/{version_id}", headers=bearer(token))).status_code == 200

    removed = await client.delete(
        f"{WORKSPACES}/{team}/members/{await member_id(client, member)}", headers=owner
    )
    assert removed.status_code == 204, removed.text
    assert (await client.get(f"/pull/{version_id}", headers=bearer(token))).status_code == 404


async def test_a_deny_rule_still_beats_a_member_token(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    token = (await new_token(client, owner))["token"]
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules",
        headers=owner,
        json={"mode": "deny", "cidr": "0.0.0.0/0"},
    )

    assert (await client.get(f"/pull/{version_id}", headers=bearer(token))).status_code == 404


async def test_a_viewer_reads_but_cannot_publish_or_change_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    team = await organization(client, owner)
    playbook_id, _ = await team_playbook(client, owner, team, private=False)
    await invite_and_accept(
        client, mailbox, team, owner, viewer, email="viewer@example.com", role="viewer"
    )

    listed = await client.get(PLAYBOOKS, headers=viewer, params={"workspace": team})
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [playbook_id]
    assert (await client.get(f"{PLAYBOOKS}/{playbook_id}", headers=viewer)).status_code == 200

    minted = await client.post(
        f"{PLAYBOOKS}/{playbook_id}/versions", headers=viewer, json={"steps": [package("curl")]}
    )
    assert minted.status_code == 403
    access = await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=viewer, json={"visibility": "private"}
    )
    assert access.status_code == 403


async def test_a_stranger_cannot_list_an_organisation(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    stranger = await sign_in(client, email="stranger@example.com", username="stranger")
    team = await organization(client, owner)

    assert (
        await client.get(PLAYBOOKS, headers=stranger, params={"workspace": team})
    ).status_code == 403
    assert (await client.get(f"{WORKSPACES}/{team}/members", headers=stranger)).status_code == 403


async def test_an_invitation_opens_only_for_its_address(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    other = await verified(client, mailbox, "other@example.com", "other")
    team = await organization(client, owner)
    await client.post(
        f"{WORKSPACES}/{team}/invitations",
        headers=owner,
        json={"email": "invited@example.com", "role": "editor"},
    )

    refused = await client.post(
        f"{INVITATIONS}/accept", headers=other, json={"token": mailbox.last_token()}
    )

    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "invitation_mismatch"


async def test_an_unverified_owner_sends_no_invitation_until_they_verify(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """W14: an invitation is mail on our domain naming a workspace the sender chose."""
    owner = await sign_in(client, email="owner@example.com", username="owner")
    team = await organization(client, owner)
    body = {"email": "invited@example.com", "role": "editor"}

    mailed = len(mailbox.messages)
    refused = await client.post(f"{WORKSPACES}/{team}/invitations", headers=owner, json=body)
    mailed_by_refusal = len(mailbox.messages) - mailed
    await client.post(f"{AUTH}/verify-email/request", headers=owner)
    await client.post(f"{AUTH}/verify-email/confirm", json={"token": mailbox.last_token()})
    sent = await client.post(f"{WORKSPACES}/{team}/invitations", headers=owner, json=body)

    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "email_unverified")
    assert mailed_by_refusal == 0
    assert sent.status_code == 201, sent.text


async def test_deleting_an_organisation_kills_its_links_and_restoring_revives_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    _, version_id = await team_playbook(client, owner, team, private=False)

    assert (await client.delete(f"{WORKSPACES}/{team}", headers=owner)).status_code == 204
    assert (await client.get(f"/pull/{version_id}")).status_code == 410
    assert (await client.get(f"{WORKSPACES}/{team}", headers=owner)).status_code == 403

    restored = await client.post(f"{WORKSPACES}/{team}/restore", headers=owner)
    assert restored.status_code == 200, restored.text
    assert (await client.get(f"/pull/{version_id}")).status_code == 200


async def test_moving_a_playbook_keeps_its_link(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    created = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={"title": "Mine", "os_target": "ubuntu", "steps": [package("nginx")]},
    )
    playbook_id, version_id = created.json()["id"], created.json()["current_version"]["id"]

    moved = await client.post(
        f"{PLAYBOOKS}/{playbook_id}/move", headers=owner, json={"workspace_id": team}
    )

    assert moved.status_code == 200, moved.text
    assert moved.json()["workspace_id"] == team
    assert (await client.get(f"/pull/{version_id}")).status_code == 200
    mine = await client.get(PLAYBOOKS, headers=owner)
    assert mine.json()["total"] == 0


async def test_the_only_owner_of_a_shared_organisation_cannot_deactivate(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    member = await verified(client, mailbox, "member@example.com", "member")
    team = await organization(client, owner)
    await invite_and_accept(
        client, mailbox, team, owner, member, email="member@example.com", role="editor"
    )

    refused = await client.post(
        "/api/v1/users/me/deactivate", headers=owner, json={"password": "correct-horse"}
    )

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "sole_owner"


async def test_the_workspace_list_puts_personal_first(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    await organization(client, owner)

    listed = (await client.get(WORKSPACES, headers=owner)).json()["items"]

    assert [(item["kind"], item["role"]) for item in listed] == [
        ("personal", "owner"),
        ("organization", "owner"),
    ]


async def test_a_deleted_organisation_takes_no_reports_from_its_members(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """Its links answer 410 already; a member's token must also stop vouching for a run report,
    since a deleted organisation grants nobody anything."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    _, version_id = await team_playbook(client, owner, team, private=True)
    token = (await new_token(client, owner))["token"]
    run = f"/pull/{version_id}/runs?status=ok&step=1&total=1&exit=0&seconds=3&os=ubuntu-24.04"
    assert (await client.post(run, headers=bearer(token))).status_code == 204

    await client.delete(f"{WORKSPACES}/{team}", headers=owner)

    assert (await client.post(run, headers=bearer(token))).status_code == 404


async def test_an_organisation_with_nobody_else_goes_with_its_owner(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """A one-person organisation is a folder: it must not block leaving, and it must not
    outlive its only member as a live workspace nobody can reach."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    _, version_id = await team_playbook(client, owner, team, private=False)

    left = await client.post(
        "/api/v1/users/me/deactivate", headers=owner, json={"password": "correct-horse"}
    )

    assert left.status_code == 204, left.text
    assert (await client.get(f"/pull/{version_id}")).status_code == 410
