"""Rollback (`ROLLBACK_SPEC.md`): an earlier version restored forward, through the mint path."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import make_public
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_four_eyes import decide, two_admins
from tests.e2e.test_pull import PLAYBOOKS, package, sign_in
from tests.e2e.test_workspaces import invite_and_accept, organization, team_playbook, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

FIRST = {"payload": package("nginx")["payload"], "context": {"cwd": "/srv"}}


async def published(
    client: httpx.AsyncClient, headers: dict[str, str], *, public: bool = True
) -> tuple[str, str]:
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={
            "title": "Web",
            "targets": ["debian", "alpine"],
            "context": {"umask": "0022"},
            "steps": [FIRST],
        },
    )
    assert created.status_code == 201, created.text
    if public:
        await make_public(client, headers, created.json()["id"])
    return created.json()["id"], created.json()["current_version"]["id"]


async def restore(
    client: httpx.AsyncClient, headers: dict[str, str], playbook_id: str, version_id: str
) -> httpx.Response:
    return await client.post(
        f"{PLAYBOOKS}/{playbook_id}/restore", headers=headers, json={"version_id": version_id}
    )


async def test_a_restore_mints_the_old_content_as_the_newest_version(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient
) -> None:
    headers = await sign_in(client)
    playbook_id, first = await published(client, headers)
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"latest_link_enabled": True}
    )
    second = await client.post(
        f"{PLAYBOOKS}/{playbook_id}/versions",
        headers=headers,
        json={"targets": ["ubuntu"], "context": {}, "steps": [package("apache2")]},
    )
    assert second.status_code == 201, second.text

    restored = await restore(client, headers, playbook_id, first)
    latest = await bare_client.get(f"/pull/{playbook_id}")
    original = (await client.get(f"/api/v1/versions/{first}", headers=headers)).json()

    assert restored.status_code == 201, restored.text
    body = restored.json()
    assert body["version_number"] == 3
    assert body["restored_from_version_id"] == first
    assert body["targets"] == ["debian", "alpine"]
    assert body["context"] == {"umask": "0022"}
    assert [(s["payload"]["name"], s["context"]) for s in body["steps"]] == [
        ("nginx", {"cwd": "/srv"})
    ]
    assert body["id"] in latest.text
    assert original["version_number"] == 1
    assert original["restored_from_version_id"] is None


async def test_what_cannot_be_restored(client: httpx.AsyncClient, migrated_url: str) -> None:
    headers = await sign_in(client)
    playbook_id, first = await published(client, headers)
    _, elsewhere = await published(client, headers)

    unchanged = await restore(client, headers, playbook_id, first)
    foreign = await restore(client, headers, playbook_id, elsewhere)
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/versions",
        headers=headers,
        json={"steps": [package("apache2")]},
    )
    await sql(migrated_url, f"UPDATE playbook_versions SET revoked_at = now() WHERE id = '{first}'")
    revoked = await restore(client, headers, playbook_id, first)

    assert (unchanged.status_code, unchanged.json()["error"]["code"]) == (
        409,
        "version_unchanged",
    )
    assert (foreign.status_code, foreign.json()["error"]["code"]) == (404, "version_not_found")
    assert (revoked.status_code, revoked.json()["error"]["code"]) == (409, "version_revoked")


async def test_a_viewer_cannot_restore(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    team = await organization(client, owner)
    await invite_and_accept(
        client, mailbox, team, owner, viewer, email="viewer@example.com", role="viewer"
    )
    playbook_id, first = await team_playbook(client, owner, team, private=False)
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/versions", headers=owner, json={"steps": [package("curl")]}
    )

    refused = await restore(client, viewer, playbook_id, first)

    assert refused.status_code == 403


async def test_with_four_eyes_a_restore_waits_like_any_edit(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """B2: a rollback that skipped approval would be the way around approval."""
    owner, admin, team = await two_admins(client, mailbox)
    playbook_id, first = await team_playbook(client, owner, team, private=False)
    await decide(client, admin, first, "approve")
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/versions", headers=owner, json={"steps": [package("curl")]}
    )

    restored = await restore(client, owner, playbook_id, first)
    served = await bare_client.get(f"/pull/{restored.json()['id']}")

    assert restored.status_code == 201, restored.text
    assert served.status_code == 404
    assert "awaiting approval" in served.text
