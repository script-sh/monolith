"""Personal access tokens over HTTP (`ACCESS_TOKENS_SPEC.md`). Every refusal must look exactly
like the 404 a private playbook gives anybody, so `/pull` never becomes a token oracle."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.e2e.conftest import PASSWORD
from tests.e2e.test_pull import PLAYBOOKS, publish, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

TOKENS = "/api/v1/users/me/tokens"


async def private_playbook(client: httpx.AsyncClient, headers: dict[str, str]) -> tuple[str, str]:
    playbook_id, version_id = await publish(client, headers)
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
    )
    return playbook_id, version_id


async def new_token(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, str]:
    created = await client.post(TOKENS, headers=headers, json={"name": "ci", "password": PASSWORD})
    assert created.status_code == 201, created.text
    body: dict[str, str] = created.json()
    return body


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


async def sql(migrated_url: str, statement: str) -> list[tuple[object, ...]]:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement))
            return [tuple(row) for row in result.all()] if result.returns_rows else []
    finally:
        await engine.dispose()


async def test_the_owners_token_opens_a_private_playbook_and_nobody_elses_does(
    client: httpx.AsyncClient,
) -> None:
    owner = await sign_in(client)
    _, version_id = await private_playbook(client, owner)
    stranger = await sign_in(client, email="other@example.com", username="stranger")
    mine = (await new_token(client, owner))["token"]
    theirs = (await new_token(client, stranger))["token"]

    assert (await client.get(f"/pull/{version_id}")).status_code == 404
    assert (await client.get(f"/pull/{version_id}", headers=bearer(theirs))).status_code == 404
    assert (
        await client.get(f"/pull/{version_id}", headers=bearer("sspat_" + "x" * 43))
    ).status_code == 404
    assert (await client.get(f"/pull/{version_id}", headers=bearer(mine))).status_code == 200


async def test_a_revoked_token_stops_on_the_next_pull(client: httpx.AsyncClient) -> None:
    owner = await sign_in(client)
    _, version_id = await private_playbook(client, owner)
    created = await new_token(client, owner)
    assert (
        await client.get(f"/pull/{version_id}", headers=bearer(created["token"]))
    ).status_code == 200

    assert (await client.delete(f"{TOKENS}/{created['id']}", headers=owner)).status_code == 204

    assert (
        await client.get(f"/pull/{version_id}", headers=bearer(created["token"]))
    ).status_code == 404
    assert (await client.delete(f"{TOKENS}/{created['id']}", headers=owner)).status_code == 404


async def test_a_deny_rule_beats_the_owners_token(client: httpx.AsyncClient) -> None:
    owner = await sign_in(client)
    playbook_id, version_id = await private_playbook(client, owner)
    secret = (await new_token(client, owner))["token"]
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules",
        headers=owner,
        json={"mode": "deny", "cidr": "127.0.0.1"},
    )

    assert (await client.get(f"/pull/{version_id}", headers=bearer(secret))).status_code == 404


async def test_a_deactivated_owners_token_stops_working(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    owner = await sign_in(client)
    _, version_id = await private_playbook(client, owner)
    secret = (await new_token(client, owner))["token"]

    await sql(migrated_url, "UPDATE users SET deleted_at = now() WHERE username = 'marat'")

    assert (await client.get(f"/pull/{version_id}", headers=bearer(secret))).status_code == 404


async def test_the_secret_is_shown_once_and_never_stored(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    owner = await sign_in(client)
    _, version_id = await private_playbook(client, owner)
    created = await new_token(client, owner)
    await client.get(f"/pull/{version_id}", headers=bearer(created["token"]))

    listed = (await client.get(TOKENS, headers=owner)).json()["items"]
    stored = await sql(migrated_url, "SELECT token_hash, prefix FROM api_tokens")

    assert created["token"].startswith("sspat_")
    assert created["token"] not in str(listed)
    assert listed[0]["last_used_at"] is not None
    assert [row[0] for row in stored] != [created["token"]]
    assert stored[0][1] == created["token"][:12]


async def test_an_account_holds_at_most_twenty_active_tokens(client: httpx.AsyncClient) -> None:
    owner = await sign_in(client)
    for _ in range(20):
        await new_token(client, owner)

    refused = await client.post(
        TOKENS, headers=owner, json={"name": "one more", "password": PASSWORD}
    )

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "token_limit"
