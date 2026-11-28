"""The public catalog (`CATALOG_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.conftest import make_public
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_four_eyes import two_admins
from tests.e2e.test_pull import PLAYBOOKS, package, sign_in
from tests.e2e.test_workspaces import invite_and_accept, organization, team_playbook, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

CATALOG = "/api/v1/catalog"


async def create(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    title: str,
    *,
    os_target: str = "ubuntu",
    tags: list[str] | None = None,
    steps: list[dict[str, Any]] | None = None,
    public: bool = True,
) -> tuple[str, str]:
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": title, "os_target": os_target, "steps": steps or [package("nginx")]},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    if public:
        await make_public(client, headers, body["id"])
    if tags:
        tagged = await client.put(
            f"{PLAYBOOKS}/{body['id']}/tags", headers=headers, json={"tags": tags}
        )
        assert tagged.status_code == 200, tagged.text
    return body["id"], body["current_version"]["id"]


async def listed(client: httpx.AsyncClient, headers: dict[str, str], playbook_id: str) -> None:
    response = await client.put(f"{PLAYBOOKS}/{playbook_id}/listing", headers=headers)
    assert response.status_code == 200, response.text


async def titles(bare_client: httpx.AsyncClient, **params: str) -> list[str]:
    response = await bare_client.get(CATALOG, params=params)
    assert response.status_code == 200, response.text
    return [item["title"] for item in response.json()["items"]]


async def test_only_a_listed_public_playbook_is_shown_and_privacy_unlists_it(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient
) -> None:
    """L1, L2: public is the default and says nothing about being shown to strangers."""
    headers = await sign_in(client)
    playbook_id, _ = await create(client, headers, "Nginx")

    before = await titles(bare_client)
    await listed(client, headers, playbook_id)
    after = await titles(bare_client)
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
    )
    hidden = await titles(bare_client)
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "public"}
    )
    back_to_public = await titles(bare_client)
    status = await client.get(f"{PLAYBOOKS}/{playbook_id}/listing", headers=headers)
    private_listing = await client.put(f"{PLAYBOOKS}/{playbook_id}/listing", headers=headers)

    assert (before, after, hidden, back_to_public) == ([], ["Nginx"], [], [])
    assert status.json()["listed"] is False
    assert private_listing.status_code == 200
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
    )
    refused = await client.put(f"{PLAYBOOKS}/{playbook_id}/listing", headers=headers)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "listing_requires_public"


async def test_a_viewer_cannot_list(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    team = await organization(client, owner)
    await invite_and_accept(
        client, mailbox, team, owner, viewer, email="viewer@example.com", role="viewer"
    )
    playbook_id, _ = await team_playbook(client, owner, team, private=False)

    refused = await client.put(f"{PLAYBOOKS}/{playbook_id}/listing", headers=viewer)

    assert refused.status_code == 403


async def test_filters_and_the_popular_order(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient
) -> None:
    headers = await sign_in(client)
    postgres_id, postgres_version = await create(
        client, headers, "Postgres", os_target="alpine", tags=["db"]
    )
    nginx_id, _ = await create(client, headers, "Nginx 100%", tags=["web"])
    for playbook_id in (postgres_id, nginx_id):
        await listed(client, headers, playbook_id)
    for _ in range(2):
        assert (await bare_client.get(f"/pull/{postgres_version}")).status_code == 200

    popular = await titles(bare_client)
    recent = await titles(bare_client, sort="recent")
    page = (await bare_client.get(CATALOG)).json()

    assert popular == ["Postgres", "Nginx 100%"]
    assert recent == ["Nginx 100%", "Postgres"]
    assert page["total"] == 2
    assert page["items"][0]["pulls_30d"] == 2
    assert page["items"][0]["author"] == {"kind": "user", "name": "marat"}
    assert await titles(bare_client, q="POST") == ["Postgres"]
    assert await titles(bare_client, q="%") == ["Nginx 100%"]
    assert await titles(bare_client, tag="web") == ["Nginx 100%"]
    assert await titles(bare_client, os_target="alpine") == ["Postgres"]
    assert await titles(bare_client, author="Marat") == ["Postgres", "Nginx 100%"]
    assert await titles(bare_client, author="nobody") == []


async def test_what_a_stranger_may_not_read_drops_out(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient, migrated_url: str, mailbox: Mailbox
) -> None:
    """L3: a deleted playbook, a revoked current version, and one waiting for approval."""
    headers = await sign_in(client)
    deleted_id, _ = await create(client, headers, "Deleted")
    revoked_id, revoked_version = await create(client, headers, "Revoked")
    for playbook_id in (deleted_id, revoked_id):
        await listed(client, headers, playbook_id)
    owner, _, team = await two_admins(client, mailbox)
    waiting_id, _ = await team_playbook(client, owner, team, private=False)
    await listed(client, owner, waiting_id)

    await client.post(
        f"{PLAYBOOKS}/{deleted_id}/delete", headers=headers, json={"confirm_title": "Deleted"}
    )
    await sql(
        migrated_url,
        f"UPDATE playbook_versions SET revoked_at = now() WHERE id = '{revoked_version}'",
    )

    assert await titles(bare_client) == []
    assert (await bare_client.get(f"{CATALOG}/{waiting_id}")).status_code == 404


async def test_the_detail_shows_the_steps_and_counts_only_public_forks(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient
) -> None:
    author = await sign_in(client)
    playbook_id, version_id = await create(
        client,
        author,
        "Greeter",
        steps=[{"payload": {"module": "raw_shell", "script": 'echo "$GREETING"'}}],
    )
    other_id, _ = await create(client, author, "Not listed")
    await listed(client, author, playbook_id)
    stranger = await sign_in(client, email="stranger@example.com", username="stranger")
    for public in (True, False):
        forked = await client.post(
            f"{PLAYBOOKS}/fork", headers=stranger, json={"version_id": version_id}
        )
        assert forked.status_code == 201, forked.text
        if public:
            await make_public(client, stranger, forked.json()["id"])

    detail = await bare_client.get(f"{CATALOG}/{playbook_id}")
    unlisted = await bare_client.get(f"{CATALOG}/{other_id}")

    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert [step["payload"]["module"] for step in body["steps"]] == ["raw_shell"]
    assert body["required_variables"] == ["GREETING"]
    assert body["review"] is None
    assert body["forks"] == 1
    assert unlisted.status_code == 404
    assert unlisted.json()["error"]["code"] == "catalog_entry_not_found"


async def test_a_move_into_another_workspace_unlists(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """W13: the listing was the source's admins' decision; the target's admins never made it."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    playbook_id, _ = await create(client, owner, "Nginx")
    await listed(client, owner, playbook_id)
    before = await titles(bare_client)

    moved = await client.post(
        f"{PLAYBOOKS}/{playbook_id}/move", headers=owner, json={"workspace_id": team}
    )
    status = await client.get(f"{PLAYBOOKS}/{playbook_id}/listing", headers=owner)

    assert moved.status_code == 200, moved.text
    assert before == ["Nginx"]
    assert await titles(bare_client) == []
    assert status.json()["listed"] is False
