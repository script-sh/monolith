"""Account and session findings of the auth audit (W2, W3, W10, W4, W5, W8): each test is
aimed at the exploit, not at the happy path."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import AUTH, EMAIL, ME, PASSWORD, make_public
from tests.e2e.test_access_tokens import new_token, sql
from tests.e2e.test_pull import PLAYBOOKS, package, sign_in

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

TOKENS = "/api/v1/users/me/tokens"


async def reset_password(
    client: httpx.AsyncClient, mailbox: Mailbox, new_password: str = "a-brand-new-passphrase"
) -> httpx.Response:
    await client.post(f"{AUTH}/password/forgot", json={"email": EMAIL})
    return await client.post(
        f"{AUTH}/password/reset", json={"token": mailbox.last_token(), "new_password": new_password}
    )


async def test_a_token_issued_before_a_password_reset_stops_working(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """W3: the cutoff was written by every reset and read by nothing, so an attacker's access
    token kept working for its whole fifteen minutes."""
    stolen = await sign_in(client)
    assert (await client.get(ME, headers=stolen)).status_code == 200
    await asyncio.sleep(1.1)

    reset = await reset_password(client, mailbox)

    assert reset.status_code == 204, reset.text
    assert (await client.get(ME, headers=stolen)).status_code == 401


async def test_logging_out_everywhere_ends_the_access_tokens_of_the_other_devices(
    client: httpx.AsyncClient,
) -> None:
    other_device = await sign_in(client)
    await asyncio.sleep(1.1)
    this_device = (
        await client.post(f"{AUTH}/login", json={"email": "user@example.com", "password": PASSWORD})
    ).json()["access_token"]

    ended = await client.post(
        f"{AUTH}/logout-all", headers={"Authorization": f"Bearer {this_device}"}
    )

    assert ended.status_code == 204, ended.text
    assert (await client.get(ME, headers=other_device)).status_code == 401


async def test_a_reset_revokes_personal_access_tokens_and_a_change_does_not(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    """W10: a token is a credential that outlives every session. A reset arrives without the
    password, so it takes the tokens too; a change needs the password, which a thief of an access
    token lacks, and must not silently break the owner's pipelines."""
    owner = await sign_in(client)
    await new_token(client, owner)

    changed = await client.post(
        f"{AUTH}/password/change",
        headers=owner,
        json={"current_password": PASSWORD, "new_password": "second-passphrase-1"},
    )
    assert changed.status_code == 204, changed.text
    active_after_change = await sql(
        migrated_url, "SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL"
    )
    reset = await reset_password(client, mailbox)
    active_after_reset = await sql(
        migrated_url, "SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL"
    )

    assert reset.status_code == 204
    assert (active_after_change, active_after_reset) == ([(1,)], [(0,)])


async def test_what_a_stolen_access_token_could_add_needs_the_password(
    client: httpx.AsyncClient,
) -> None:
    """W2: personal access tokens, and the other doors that need no more than a bearer."""
    stolen = await sign_in(client)

    without = await client.post(TOKENS, headers=stolen, json={"name": "backdoor"})
    wrong = await client.post(
        TOKENS, headers=stolen, json={"name": "backdoor", "password": "not-the-password"}
    )
    setup = await client.post(f"{AUTH}/mfa/setup", headers=stolen)

    assert (without.status_code, without.json()["error"]["code"]) == (
        403,
        "reauthentication_required",
    )
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (401, "invalid_credentials")
    assert (setup.status_code, setup.json()["error"]["code"]) == (
        403,
        "reauthentication_required",
    )
    assert (await client.get(TOKENS, headers=stolen)).json()["items"] == []


async def test_guessing_the_password_at_a_reauthenticated_endpoint_is_throttled(
    client: httpx.AsyncClient,
) -> None:
    stolen = await sign_in(client)
    guess = {"name": "backdoor", "password": "not-the-password"}

    for _ in range(5):
        await client.post(TOKENS, headers=stolen, json=guess)
    right = await client.post(TOKENS, headers=stolen, json={**guess, "password": PASSWORD})

    assert right.status_code == 429


async def test_a_playbook_moved_into_a_four_eyes_workspace_waits_for_its_admin(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """W4: the version was never seen by a second admin of the workspace it was moved into."""
    from tests.e2e.test_four_eyes import decide, two_admins

    owner, admin, team = await two_admins(client, mailbox)
    created = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={"title": "Mine", "os_target": "ubuntu", "steps": [package("nginx")]},
    )
    playbook_id, version_id = created.json()["id"], created.json()["current_version"]["id"]
    await make_public(client, owner, playbook_id)
    assert (await client.get(f"/pull/{version_id}")).status_code == 200

    moved = await client.post(
        f"{PLAYBOOKS}/{playbook_id}/move", headers=owner, json={"workspace_id": team}
    )
    waiting = await client.get(f"/pull/{version_id}")
    approved = await decide(client, admin, version_id, "approve")

    assert moved.status_code == 200, moved.text
    assert waiting.status_code == 404
    assert "awaiting approval" in waiting.text
    assert approved.status_code == 204, approved.text
    assert (await client.get(f"/pull/{version_id}")).status_code == 200
