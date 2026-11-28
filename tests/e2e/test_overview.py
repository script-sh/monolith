"""The account overview over HTTP: what it counts, and what it must not count."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import make_public
from tests.e2e.test_pull import PLAYBOOKS, package, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

OVERVIEW = "/api/v1/overview"


async def create(
    client: httpx.AsyncClient, headers: dict[str, str], title: str, *, public: bool = True
) -> tuple[str, str]:
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": title, "os_target": "ubuntu", "steps": [package("nginx")]},
    )
    assert created.status_code == 201, created.text
    if public:
        await make_public(client, headers, created.json()["id"])
    return created.json()["id"], created.json()["current_version"]["id"]


async def test_the_overview_counts_only_the_callers_live_playbooks(
    client: httpx.AsyncClient,
) -> None:
    """A deleted playbook and somebody else's must vanish from every number - the totals, the
    most-pulled list and the recent list."""
    headers = await sign_in(client)
    stranger = await sign_in(client, email="other@example.com", username="stranger")
    kept, kept_version = await create(client, headers, "Kept")
    gone, gone_version = await create(client, headers, "Gone")
    _, theirs_version = await create(client, stranger, "Theirs")
    await client.patch(
        f"{PLAYBOOKS}/{kept}/access", headers=headers, json={"visibility": "private"}
    )
    await client.put(f"{PLAYBOOKS}/{kept}/tags", headers=headers, json={"tags": ["web", "db"]})
    also, _ = await create(client, headers, "Also kept")
    await client.put(f"{PLAYBOOKS}/{also}/tags", headers=headers, json={"tags": ["web"]})
    await client.post(
        f"{PLAYBOOKS}/{kept}/versions", headers=headers, json={"steps": [package("curl")]}
    )
    for version in (gone_version, gone_version, theirs_version):
        await client.get(f"/pull/{version}")
    await client.patch(f"{PLAYBOOKS}/{kept}/access", headers=headers, json={"visibility": "public"})
    await client.get(f"/pull/{kept_version}")
    await client.post(f"{PLAYBOOKS}/{gone}/delete", headers=headers, json={"confirm_title": "Gone"})

    body = (await client.get(OVERVIEW, headers=headers)).json()

    assert (body["playbooks"], body["private"], body["versions"], body["tags"]) == (2, 0, 3, 2)
    assert body["pulls"]["count"] == 1
    assert [row["title"] for row in body["most_pulled"]] == ["Kept"]
    assert sorted(row["title"] for row in body["recently_updated"]) == ["Also kept", "Kept"]


async def test_an_empty_account_has_an_overview_of_zeros(client: httpx.AsyncClient) -> None:
    body = (await client.get(OVERVIEW, headers=await sign_in(client))).json()

    assert body["pulls"] == {"count": 0, "last_pulled_at": None}
    assert (body["playbooks"], body["most_pulled"], body["recently_updated"]) == (0, [], [])
