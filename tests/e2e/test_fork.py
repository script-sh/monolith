"""Forking over HTTP (`FORK_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_policies import set_policy
from tests.e2e.test_pull import PLAYBOOKS, sign_in
from tests.e2e.test_workspaces import invite_and_accept, organization, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

FORK = f"{PLAYBOOKS}/fork"
STEPS: list[dict[str, Any]] = [
    {"payload": {"module": "package", "name": "nginx"}},
    {
        "payload": {"module": "directory", "path": "/srv/edge"},
        "context": {"cwd": "/srv", "env": {"MODE": "check"}},
    },
]


async def playbook(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    workspace_id: str | None = None,
    private: bool = False,
) -> tuple[str, str]:
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={
            "title": "Edge proxy",
            "os_target": "alpine",
            "context": {"env": {"TIER": "edge"}},
            "steps": STEPS,
            **({"workspace_id": workspace_id} if workspace_id else {}),
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    if private:
        closed = await client.patch(
            f"{PLAYBOOKS}/{body['id']}/access", headers=headers, json={"visibility": "private"}
        )
        assert closed.status_code == 200, closed.text
    return body["id"], body["current_version"]["id"]


async def test_a_member_forks_a_private_version_and_the_fork_stays_private(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    member = await verified(client, mailbox, "member@example.com", "member")
    await invite_and_accept(
        client, mailbox, team, owner, member, email="member@example.com", role="viewer"
    )
    _, version_id = await playbook(client, owner, workspace_id=team, private=True)

    forked = await client.post(FORK, headers=member, json={"version_id": version_id})

    assert forked.status_code == 201, forked.text
    body = forked.json()
    assert body["title"] == "Edge proxy (fork)"
    assert body["visibility"] == "private"
    assert body["forked_from_version_id"] == version_id
    assert body["workspace_id"] != team
    assert body["default_os_target"] == "alpine"
    assert body["default_context"] == {"env": {"TIER": "edge"}}
    steps = body["current_version"]["steps"]
    assert [step["payload"]["module"] for step in steps] == ["package", "directory"]
    assert steps[1]["context"] == {"cwd": "/srv", "env": {"MODE": "check"}}


async def test_a_stranger_forks_only_what_an_anonymous_pull_would_serve(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    author = await sign_in(client)
    stranger = await sign_in(client, email="stranger@example.com", username="stranger")
    _, public = await playbook(client, author)
    _, private = await playbook(client, author, private=True)
    revoked_id, revoked = await playbook(client, author)
    await client.post(
        f"{PLAYBOOKS}/{revoked_id}/delete", headers=author, json={"confirm_title": "Edge proxy"}
    )
    _, waiting = await playbook(client, author)
    await sql(
        migrated_url,
        f"INSERT INTO version_approvals (version_id, state, requested_by, requested_at) "
        f"SELECT '{waiting}', 'pending', user_id, now() FROM playbooks "
        f"WHERE current_version_id = '{waiting}'",
    )
    await sql(
        migrated_url,
        "INSERT INTO workspace_policies (workspace_id, denylist, analysis_gate, four_eyes) "
        f"SELECT workspace_id, '[]', 'off', true FROM playbooks WHERE current_version_id = "
        f"'{waiting}'",
    )
    unknown = "00000000-0000-7000-8000-000000000000"

    allowed = await client.post(FORK, headers=stranger, json={"version_id": public})
    refused = [
        await client.post(FORK, headers=stranger, json={"version_id": version_id})
        for version_id in (private, revoked, waiting, unknown)
    ]

    assert allowed.status_code == 201, allowed.text
    assert allowed.json()["visibility"] == "public"
    assert {response.status_code for response in refused} == {404}
    assert len({response.text for response in refused}) == 1


async def test_the_target_workspaces_denylist_applies(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    await set_policy(client, owner, team, [{"kind": "package", "value": "nginx"}])
    _, version_id = await playbook(client, owner)

    refused = await client.post(
        FORK, headers=owner, json={"version_id": version_id, "workspace_id": team}
    )
    listed = await client.get(PLAYBOOKS, headers=owner, params={"workspace": team})

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "policy_violation"
    assert listed.json()["total"] == 0


async def test_forking_into_an_organisation_needs_edit_there(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, team, owner, viewer, email="viewer@example.com", role="viewer"
    )
    _, version_id = await playbook(client, viewer)

    refused = await client.post(
        FORK, headers=viewer, json={"version_id": version_id, "workspace_id": team}
    )

    assert refused.status_code == 403


async def test_a_stranger_cannot_fork_what_the_pull_refuses_after_its_access_check(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    """W9: an expired or used-up link and a denied address used to fork the full steps that
    `/pull` refused; the author, a member, still forks them."""
    author = await sign_in(client)
    stranger = await sign_in(client, email="stranger@example.com", username="stranger")
    _, expired = await playbook(client, author)
    await client.put(
        f"/api/v1/versions/{expired}/limits",
        headers=author,
        json={"expires_at": "2099-01-01T00:00:00Z"},
    )
    await sql(
        migrated_url,
        f"UPDATE version_limits SET expires_at = now() - interval '1 second' "
        f"WHERE version_id = '{expired}'",
    )
    _, used_up = await playbook(client, author)
    await client.put(f"/api/v1/versions/{used_up}/limits", headers=author, json={"max_pulls": 1})
    assert (await client.get(f"/pull/{used_up}")).status_code == 200
    denied_id, denied = await playbook(client, author)
    await client.post(
        f"{PLAYBOOKS}/{denied_id}/ip-rules",
        headers=author,
        json={"mode": "deny", "cidr": "127.0.0.1/32"},
    )

    refused = [
        await client.post(FORK, headers=stranger, json={"version_id": version_id})
        for version_id in (expired, used_up, denied)
    ]
    own = await client.post(FORK, headers=author, json={"version_id": used_up})

    assert [response.status_code for response in refused] == [404, 404, 404]
    assert {response.json()["error"]["code"] for response in refused} == {"version_not_found"}
    assert own.status_code == 201, own.text
