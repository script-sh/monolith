"""Short ids over HTTP: `/r/<short>`, `/pull/<short>` and `GET /short-ids/{short}`.

The property that matters is that a short link is never a weaker door than `/pull/<uuid>`: each
case below makes `/pull` refuse a version one way, and `/r` must refuse it the same way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.app.application.playbooks.services.short_ids import issue_short_id
from src.app.domain.playbooks.value_objects.short_id import ShortId
from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from tests.e2e.conftest import make_public
from tests.e2e.test_access_tokens import bearer, new_token
from tests.e2e.test_four_eyes import decide, two_admins
from tests.e2e.test_policies import judged, limit, owner_and_team, set_policy
from tests.e2e.test_pull import PLAYBOOKS, assert_is_commented, package, sign_in
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

SHORT_IDS = "/api/v1/short-ids"


async def created(
    client: httpx.AsyncClient, headers: dict[str, str], *, public: bool = True
) -> dict[str, Any]:
    response = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": "Nginx", "os_target": "ubuntu", "steps": [package("nginx")]},
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    if public:
        await make_public(client, headers, body["id"])
    return body


async def next_version(
    client: httpx.AsyncClient, headers: dict[str, str], playbook_id: str, name: str
) -> dict[str, Any]:
    response = await client.post(
        f"{PLAYBOOKS}/{playbook_id}/versions",
        headers=headers,
        json={"steps": [package(name)]},
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def short_of(client: httpx.AsyncClient, headers: dict[str, str], version_id: str) -> str:
    response = await client.get(f"/api/v1/versions/{version_id}", headers=headers)
    assert response.status_code == 200, response.text
    short: str = response.json()["short_id"]
    return short


type Refusal = Callable[[httpx.AsyncClient, Mailbox, str], Awaitable[tuple[str, str]]]


async def private(client: httpx.AsyncClient, mailbox: Mailbox, url: str) -> tuple[str, str]:
    owner = await sign_in(client)
    body = await created(client, owner)
    await client.patch(
        f"{PLAYBOOKS}/{body['id']}/access", headers=owner, json={"visibility": "private"}
    )
    return body["current_version"]["id"], body["current_version"]["short_id"]


async def revoked(client: httpx.AsyncClient, mailbox: Mailbox, url: str) -> tuple[str, str]:
    owner = await sign_in(client)
    body = await created(client, owner)
    deleted = await client.request(
        "POST", f"{PLAYBOOKS}/{body['id']}/delete", headers=owner, json={"confirm_title": "Nginx"}
    )
    assert deleted.status_code == 204, deleted.text
    return body["current_version"]["id"], body["current_version"]["short_id"]


async def ip_denied(client: httpx.AsyncClient, mailbox: Mailbox, url: str) -> tuple[str, str]:
    owner = await sign_in(client)
    body = await created(client, owner)
    denied = await client.post(
        f"{PLAYBOOKS}/{body['id']}/ip-rules",
        headers=owner,
        json={"mode": "deny", "cidr": "127.0.0.1/32"},
    )
    assert denied.status_code == 201, denied.text
    return body["current_version"]["id"], body["current_version"]["short_id"]


async def held(client: httpx.AsyncClient, mailbox: Mailbox, url: str) -> tuple[str, str]:
    owner, team = await owner_and_team(client, mailbox)
    await set_policy(client, owner, team, [], gate="high")
    _, version_id = await team_playbook(client, owner, team, private=False)
    await judged(url, version_id, "critical", "completed")
    return version_id, await short_of(client, owner, version_id)


async def awaiting(client: httpx.AsyncClient, mailbox: Mailbox, url: str) -> tuple[str, str]:
    owner, _, team = await two_admins(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)
    return version_id, await short_of(client, owner, version_id)


async def used_up(client: httpx.AsyncClient, mailbox: Mailbox, url: str) -> tuple[str, str]:
    owner = await sign_in(client)
    body = await created(client, owner)
    version_id = body["current_version"]["id"]
    assert (await limit(client, owner, version_id, max_pulls=1)).status_code == 200
    assert (await client.get(f"/pull/{version_id}")).status_code == 200
    return version_id, body["current_version"]["short_id"]


@pytest.mark.parametrize(
    ("refusal", "status"),
    [
        (private, 404),
        (revoked, 410),
        (ip_denied, 404),
        (held, 403),
        (awaiting, 404),
        (used_up, 410),
    ],
)
async def test_a_short_link_refuses_whatever_pull_refuses(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    refusal: Refusal,
    status: int,
) -> None:
    version_id, short = await refusal(client, mailbox, migrated_url)

    by_uuid = await client.get(f"/pull/{version_id}")
    by_short = await client.get(f"/r/{short}")
    signature = await client.get(f"/r/{short}/signature")

    assert by_uuid.status_code == status
    assert (by_short.status_code, by_short.text) == (status, by_uuid.text)
    assert signature.status_code == status
    assert_is_commented(by_short)


async def test_a_members_token_opens_a_private_short_id_on_pull_only(
    client: httpx.AsyncClient,
) -> None:
    owner = await sign_in(client)
    body = await created(client, owner)
    await client.patch(
        f"{PLAYBOOKS}/{body['id']}/access", headers=owner, json={"visibility": "private"}
    )
    token = bearer((await new_token(client, owner))["token"])
    short = body["current_version"]["short_id"]

    assert (await client.get(f"/pull/{short}", headers=token)).status_code == 200
    assert (await client.get(f"/pull/{short}/signature", headers=token)).status_code == 200
    assert (await client.get(f"/r/{short}", headers=token)).status_code == 404


async def test_r_takes_only_a_short_id(client: httpx.AsyncClient) -> None:
    owner = await sign_in(client)
    body = await created(client, owner)

    by_uuid = await client.get(f"/r/{body['current_version']['id']}")
    served = await client.get(f"/r/{body['current_version']['short_id']}")

    assert by_uuid.status_code == 404
    assert_is_commented(by_uuid)
    assert served.status_code == 200
    assert served.text == (await client.get(f"/pull/{body['current_version']['id']}")).text


async def test_a_playbook_short_id_follows_the_latest_servable_version(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, admin, team = await two_admins(client, mailbox)
    playbook_id, first = await team_playbook(client, owner, team, private=False)
    assert (await decide(client, admin, first, "approve")).status_code == 204
    detail = (await client.get(f"{PLAYBOOKS}/{playbook_id}", headers=owner)).json()
    short = detail["short_id"]
    assert short != detail["current_version"]["short_id"]

    assert (await client.get(f"/r/{short}")).status_code == 404
    await client.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=owner, json={"latest_link_enabled": True}
    )
    assert "-- nginx" in (await client.get(f"/r/{short}")).text

    second = await next_version(client, owner, playbook_id, "redis-server")
    waiting = await client.get(f"/r/{short}")
    assert "-- nginx" in waiting.text
    assert "redis-server" not in waiting.text

    assert (await decide(client, admin, second["id"], "approve")).status_code == 204
    assert "-- redis-server" in (await client.get(f"/r/{short}")).text


async def test_a_short_id_resolves_for_a_member_and_is_404_for_anybody_else(
    client: httpx.AsyncClient,
) -> None:
    owner = await sign_in(client)
    body = await created(client, owner)
    stranger = await sign_in(client, email="other@example.com", username="stranger")
    version_short = body["current_version"]["short_id"]

    pinned = await client.get(f"{SHORT_IDS}/{version_short}", headers=owner)
    latest = await client.get(f"{SHORT_IDS}/{body['short_id']}", headers=owner)
    theirs = await client.get(f"{SHORT_IDS}/{version_short}", headers=stranger)

    assert pinned.json() == {
        "short_id": version_short,
        "playbook_id": body["id"],
        "version_id": body["current_version"]["id"],
    }
    assert latest.json()["version_id"] is None
    assert theirs.status_code == 404
    assert theirs.json()["error"]["code"] == "short_id_not_found"


async def test_a_short_id_held_by_a_version_is_never_issued_to_a_playbook(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    """The unique index is per table, so only this check keeps a version and a playbook from
    sharing a short id - which would make `/r/<short>` serve whichever resolves first."""
    owner = await sign_in(client)
    body = await created(client, owner)
    held_by_version = ShortId(body["current_version"]["short_id"])
    held_by_playbook = ShortId(body["short_id"])
    fresh = ShortId("zzzzzzzz")
    draws = iter([held_by_version, held_by_playbook, fresh])

    engine = create_async_engine(migrated_url)
    try:
        async with AsyncSession(engine) as session:
            issued = await issue_short_id(
                SqlAlchemyPlaybookRepository(session), lambda: next(draws)
            )
    finally:
        await engine.dispose()

    assert issued == fresh
