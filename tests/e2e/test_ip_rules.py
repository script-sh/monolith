"""IP rules over HTTP: the owner API that stores them and the pull they govern.

The test client connects as 127.0.0.1 with no trusted proxy hops, so that is the address every
rule here is written against.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.test_pull import PLAYBOOKS, assert_is_commented, publish, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

CLIENT = "127.0.0.1"


async def add_rule(
    client: httpx.AsyncClient, headers: dict[str, str], playbook_id: str, mode: str, cidr: str
) -> httpx.Response:
    return await client.post(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules", headers=headers, json={"mode": mode, "cidr": cidr}
    )


async def test_a_deny_rule_takes_effect_on_the_next_pull_even_for_a_cached_copy(
    client: httpx.AsyncClient,
) -> None:
    """The pinned form answers `private, no-cache` and compares its ETag only after the policy, so
    a client revalidating a copy it already holds is refused the moment the rule lands - rather
    than told 304 and left running a script it is no longer allowed to fetch."""
    headers = await sign_in(client)
    playbook_id, version_id = await publish(client, headers)
    first = await client.get(f"/pull/{version_id}")
    assert first.status_code == 200
    etag = first.headers["etag"]

    assert (await add_rule(client, headers, playbook_id, "deny", CLIENT)).status_code == 201

    refused = await client.get(f"/pull/{version_id}", headers={"If-None-Match": etag})
    assert refused.status_code == 404
    assert_is_commented(refused)


async def test_a_private_playbook_opens_only_to_its_allowed_network(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)
    playbook_id, version_id = await publish(client, headers)
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
    )
    assert (await client.get(f"/pull/{version_id}")).status_code == 404

    added = await add_rule(client, headers, playbook_id, "allow", "127.0.0.0/8")
    assert added.status_code == 201
    assert (await client.get(f"/pull/{version_id}")).status_code == 200

    removed = await client.delete(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules/{added.json()['id']}", headers=headers
    )
    assert removed.status_code == 204
    assert (await client.get(f"/pull/{version_id}")).status_code == 404


async def test_rules_are_the_owners_alone(client: httpx.AsyncClient) -> None:
    owner = await sign_in(client)
    playbook_id, _ = await publish(client, owner)
    stranger = await sign_in(client, email="other@example.com", username="stranger")

    listed = await client.get(f"{PLAYBOOKS}/{playbook_id}/ip-rules", headers=stranger)
    added = await add_rule(client, stranger, playbook_id, "allow", "0.0.0.0/0")

    assert (listed.status_code, added.status_code) == (403, 403)
    mine = await client.get(f"{PLAYBOOKS}/{playbook_id}/ip-rules", headers=owner)
    assert mine.json() == {"items": []}


async def test_a_typo_is_refused_naming_both_readings_and_a_duplicate_is_a_conflict(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)
    playbook_id, _ = await publish(client, headers)

    typo = await add_rule(client, headers, playbook_id, "allow", "10.0.0.1/8")
    assert typo.status_code == 422
    assert typo.json()["error"]["code"] == "invalid_cidr"
    assert "10.0.0.0/8" in typo.text and "10.0.0.1/32" in typo.text

    assert (await add_rule(client, headers, playbook_id, "deny", "10.0.0.1")).status_code == 201
    duplicate = await add_rule(client, headers, playbook_id, "deny", "10.0.0.1/32")
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "ip_rule_exists"
