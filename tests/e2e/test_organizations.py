"""Organisations over HTTP (`ORGANIZATIONS_SPEC.md`): an organisation role runs the organisation
and opens nothing inside a team, leaving the organisation leaves every team of it, and deleting
one takes its teams with it and brings back exactly those.

Organisation invitations are a later change, so people enter an organisation here by a row the
test writes, which is what an accepted invitation will write."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from tests.e2e.test_access_tokens import bearer, new_token, sql
from tests.e2e.test_pull import sign_in
from tests.e2e.test_workspaces import member_id, team_playbook, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

ORGANIZATIONS = "/api/v1/organizations"
WORKSPACES = "/api/v1/workspaces"
USERS = "/api/v1/users"
PASSWORD = "correct-horse"


async def create_organization(
    client: httpx.AsyncClient, headers: dict[str, str], name: str = "Acme"
) -> str:
    created = await client.post(ORGANIZATIONS, headers=headers, json={"name": name})
    assert created.status_code == 201, created.text
    organization_id: str = created.json()["id"]
    return organization_id


async def create_team(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    organization_id: str,
    name: str = "Core",
    **body: object,
) -> str:
    created = await client.post(
        f"{ORGANIZATIONS}/{organization_id}/teams", headers=headers, json={"name": name, **body}
    )
    assert created.status_code == 201, created.text
    team_id: str = created.json()["id"]
    return team_id


async def enter(migrated_url: str, organization_id: str, user_id: int, role: str) -> None:
    await sql(
        migrated_url,
        f"INSERT INTO organization_members (organization_id, user_id, role) "
        f"VALUES ('{organization_id}', {user_id}, '{role}')",
    )


async def person(client: httpx.AsyncClient, name: str) -> tuple[dict[str, str], int]:
    headers = await sign_in(client, email=f"{name}@example.com", username=name)
    return headers, await member_id(client, headers)


async def team_members(client: httpx.AsyncClient, headers: dict[str, str], team: str) -> set[int]:
    listed = await client.get(f"{WORKSPACES}/{team}/members", headers=headers)
    assert listed.status_code == 200, listed.text
    return {item["user_id"] for item in listed.json()["items"]}


async def test_an_organisation_role_opens_nothing_inside_a_team_until_the_person_joins(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    """The five reads that bypass `Principal` - a pull token, a chat, the workspace list - see
    team membership only, so an organisation admin who has not joined is a stranger there."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization = await create_organization(client, owner)
    team = await create_team(client, owner, organization)
    _, version_id = await team_playbook(client, owner, team, private=True)
    alice, alice_id = await person(client, "alice")
    await enter(migrated_url, organization, alice_id, "admin")
    token = bearer((await new_token(client, alice))["token"])

    summary = await client.get(f"{ORGANIZATIONS}/{organization}/teams", headers=alice)
    assert summary.status_code == 200
    (listed,) = summary.json()["items"]
    assert listed["my_role"] is None
    assert [owner_["username"] for owner_ in listed["owners"]] == ["owner"]
    assert (await client.get(f"{WORKSPACES}/{team}", headers=alice)).status_code == 403
    assert (await client.get(f"{WORKSPACES}/{team}/members", headers=alice)).status_code == 403
    assert (
        await client.get(f"{WORKSPACES}/{team}/assistant/sessions", headers=alice)
    ).status_code == 403
    assert (await client.get(f"/pull/{version_id}", headers=token)).status_code == 404
    mine = await client.get(WORKSPACES, headers=alice)
    assert [item["kind"] for item in mine.json()["items"]] == ["personal"]

    above_cap = await client.post(
        f"{ORGANIZATIONS}/{organization}/teams/{team}/members",
        headers=alice,
        json={"user_id": alice_id, "role": "owner"},
    )
    assert above_cap.status_code == 403
    joined = await client.post(
        f"{ORGANIZATIONS}/{organization}/teams/{team}/members",
        headers=alice,
        json={"user_id": alice_id},
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["role"] == "admin"
    assert (await client.get(f"/pull/{version_id}", headers=token)).status_code == 200
    opened = await client.get(f"{WORKSPACES}/{team}", headers=alice)
    assert opened.json()["organization"]["role"] == "admin"

    bob, bob_id = await person(client, "bob")
    await enter(migrated_url, organization, bob_id, "member")
    assert (await client.get(f"{ORGANIZATIONS}/{organization}", headers=bob)).status_code == 200
    assert (
        await client.get(f"{ORGANIZATIONS}/{organization}/teams", headers=bob)
    ).status_code == 403
    people = await client.get(f"{ORGANIZATIONS}/{organization}/members", headers=bob)
    assert {item["email"] for item in people.json()["items"]} == {None}


async def test_an_admin_creates_a_team_with_no_owner_and_cannot_hand_one_out(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    owner, _ = await person(client, "owner")
    organization = await create_organization(client, owner)
    admin, admin_id = await person(client, "manager")
    await enter(migrated_url, organization, admin_id, "admin")

    team = await create_team(client, admin, organization, "Platform")

    assert [(m["user_id"], m["role"]) for m in await _members(client, admin, team)] == [
        (admin_id, "admin")
    ]
    listed = await client.get(f"{ORGANIZATIONS}/{organization}/teams", headers=admin)
    assert listed.json()["items"][0]["owners"] == []


async def _members(
    client: httpx.AsyncClient, headers: dict[str, str], team: str
) -> list[dict[str, object]]:
    listed = await client.get(f"{WORKSPACES}/{team}/members", headers=headers)
    assert listed.status_code == 200, listed.text
    items: list[dict[str, object]] = listed.json()["items"]
    return items


async def test_a_team_admin_adds_only_organisation_members_and_never_by_email(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization = await create_organization(client, owner)
    team = await create_team(client, owner, organization)
    inside, inside_id = await person(client, "inside")
    _, outside_id = await person(client, "outside")
    await enter(migrated_url, organization, inside_id, "member")
    standalone = (await client.post(WORKSPACES, headers=owner, json={"name": "Solo"})).json()["id"]

    refused = await client.post(
        f"{WORKSPACES}/{team}/members",
        headers=owner,
        json={"user_id": outside_id, "role": "viewer"},
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (
        409,
        "not_organization_member",
    )
    alone = await client.post(
        f"{WORKSPACES}/{standalone}/members",
        headers=owner,
        json={"user_id": inside_id, "role": "viewer"},
    )
    assert (alone.status_code, alone.json()["error"]["code"]) == (409, "organization_required")
    by_mail = await client.post(
        f"{WORKSPACES}/{team}/invitations",
        headers=owner,
        json={"email": "outside@example.com", "role": "viewer"},
    )
    assert (by_mail.status_code, by_mail.json()["error"]["code"]) == (409, "organization_managed")

    added = await client.post(
        f"{WORKSPACES}/{team}/members", headers=owner, json={"user_id": inside_id, "role": "admin"}
    )
    assert added.status_code == 201, added.text
    again = await client.post(
        f"{WORKSPACES}/{team}/members", headers=owner, json={"user_id": inside_id, "role": "viewer"}
    )
    assert again.json()["error"]["code"] == "already_member"
    own_rank = await client.post(
        f"{WORKSPACES}/{team}/members",
        headers=inside,
        json={"user_id": outside_id, "role": "admin"},
    )
    assert own_rank.status_code == 403


async def test_leaving_the_organisation_leaves_every_team_and_archived_ones_cannot_be_restored(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    """D9 and A1: a removed owner of an archived team must not be able to bring it back, and
    the team-level last-owner guard does not stand in the way of removal."""
    owner, _ = await person(client, "owner")
    organization = await create_organization(client, owner)
    leaver, leaver_id = await person(client, "leaver")
    await enter(migrated_url, organization, leaver_id, "member")
    live = await create_team(client, owner, organization, "Live", user_id=leaver_id)
    archived = await create_team(client, owner, organization, "Archived", user_id=leaver_id)
    assert (
        await client.delete(f"{ORGANIZATIONS}/{organization}/teams/{archived}", headers=owner)
    ).status_code == 204
    assert (await client.get(f"{WORKSPACES}/{live}", headers=leaver)).status_code == 200

    removed = await client.delete(
        f"{ORGANIZATIONS}/{organization}/members/{leaver_id}", headers=owner
    )

    assert removed.status_code == 204, removed.text
    assert (await client.get(f"{WORKSPACES}/{live}", headers=leaver)).status_code == 403
    assert [w["kind"] for w in (await client.get(WORKSPACES, headers=leaver)).json()["items"]] == [
        "personal"
    ]
    restored = await client.post(f"{WORKSPACES}/{archived}/restore", headers=leaver)
    assert restored.status_code == 403
    left = await sql(
        migrated_url,
        f"SELECT count(*) FROM workspace_members WHERE user_id = {leaver_id} "
        f"AND workspace_id IN ('{live}', '{archived}')",
    )
    assert left == [(0,)]


async def test_only_the_last_organisation_owner_blocks_leaving_and_the_ranks_hold(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    first, first_id = await person(client, "first")
    organization = await create_organization(client, first)
    second, second_id = await person(client, "second")
    admin, admin_id = await person(client, "manager")
    _, other_id = await person(client, "other")
    await enter(migrated_url, organization, second_id, "owner")
    await enter(migrated_url, organization, admin_id, "admin")
    await enter(migrated_url, organization, other_id, "admin")
    members = f"{ORGANIZATIONS}/{organization}/members"

    assert (await client.delete(f"{members}/{other_id}", headers=admin)).status_code == 403
    assert (await client.delete(f"{members}/{first_id}", headers=admin)).status_code == 403
    assert (
        await client.patch(f"{members}/{admin_id}", headers=admin, json={"role": "owner"})
    ).status_code == 403
    assert (
        await client.patch(f"{members}/{second_id}", headers=first, json={"role": "admin"})
    ).status_code == 200
    assert (
        await client.patch(f"{members}/{first_id}", headers=second, json={"role": "member"})
    ).status_code == 403

    refused = await client.delete(f"{members}/{first_id}", headers=first)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "last_owner")
    demoted = await client.patch(f"{members}/{first_id}", headers=first, json={"role": "member"})
    assert (demoted.status_code, demoted.json()["error"]["code"]) == (409, "last_owner")


async def test_deleting_an_organisation_archives_its_teams_and_restore_returns_exactly_those(
    client: httpx.AsyncClient,
) -> None:
    owner, _ = await person(client, "owner")
    organization = await create_organization(client, owner)
    early = await create_team(client, owner, organization, "Early")
    late = await create_team(client, owner, organization, "Late")
    _, early_version = await team_playbook(client, owner, early, private=False)
    _, late_version = await team_playbook(client, owner, late, private=False)
    assert (
        await client.delete(f"{ORGANIZATIONS}/{organization}/teams/{early}", headers=owner)
    ).status_code == 204

    assert (
        await client.delete(f"{ORGANIZATIONS}/{organization}", headers=owner)
    ).status_code == 204

    assert (await client.get(f"/pull/{late_version}")).status_code == 410
    assert (await client.get(ORGANIZATIONS, headers=owner)).json()["items"] == []
    under_deleted = await client.post(
        f"{ORGANIZATIONS}/{organization}/teams/{early}/restore", headers=owner
    )
    assert (under_deleted.status_code, under_deleted.json()["error"]["code"]) == (
        409,
        "organization_deleted",
    )
    via_workspace = await client.post(f"{WORKSPACES}/{early}/restore", headers=owner)
    assert via_workspace.json()["error"]["code"] == "organization_deleted"

    restored = await client.post(f"{ORGANIZATIONS}/{organization}/restore", headers=owner)

    assert restored.status_code == 200, restored.text
    assert restored.json()["team_count"] == 1
    assert (await client.get(f"/pull/{late_version}")).status_code == 200
    assert (await client.get(f"/pull/{early_version}")).status_code == 410
    brought_back = await client.post(
        f"{ORGANIZATIONS}/{organization}/teams/{early}/restore", headers=owner
    )
    assert brought_back.status_code == 200, brought_back.text
    assert (await client.get(f"/pull/{early_version}")).status_code == 200


async def test_deactivation_never_deletes_an_organisation_someone_else_belongs_to(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    """K13 over organisations: a sole owner with other members is refused, a sole member takes
    the organisation (and its teams) along, and a co-owner leaves it standing."""
    sole, _ = await person(client, "sole")
    crowded = await create_organization(client, sole, "Crowded")
    _, guest_id = await person(client, "guest")
    await enter(migrated_url, crowded, guest_id, "member")
    refused = await client.post(f"{USERS}/me/deactivate", headers=sole, json={"password": PASSWORD})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "sole_owner")

    await sql(
        migrated_url, f"UPDATE organization_members SET role = 'owner' WHERE user_id = {guest_id}"
    )
    assert (
        await client.post(f"{USERS}/me/deactivate", headers=sole, json={"password": PASSWORD})
    ).status_code == 204
    standing = await sql(
        migrated_url, f"SELECT deleted_at IS NULL FROM organizations WHERE id = '{crowded}'"
    )
    assert standing == [(True,)]

    alone, _ = await person(client, "alone")
    private = await create_organization(client, alone, "Private")
    team = await create_team(client, alone, private)
    assert (
        await client.post(f"{USERS}/me/deactivate", headers=alone, json={"password": PASSWORD})
    ).status_code == 204
    gone = await sql(
        migrated_url,
        f"SELECT (SELECT deleted_at IS NOT NULL FROM organizations WHERE id = '{private}'), "
        f"(SELECT deleted_at IS NOT NULL FROM workspaces WHERE id = '{team}')",
    )
    assert gone == [(True, True)]


async def test_a_member_removal_and_a_team_add_racing_each_other_never_leave_a_stranger_in_a_team(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    """9f: both take the organisation row first, so one waits for the other, nothing
    deadlocks, and whichever order wins the team ends without the removed person."""
    owner, _ = await person(client, "owner")
    organization = await create_organization(client, owner)
    team = await create_team(client, owner, organization)
    for round_ in range(6):
        ((guest_id,),) = await sql(
            migrated_url,
            "INSERT INTO users (email, username, confusable_skeleton, username_claimed_at) "
            f"VALUES ('guest{round_}@example.com', 'guest{round_}', 'guest{round_}', now()) "
            "RETURNING id",
        )
        assert isinstance(guest_id, int)
        await enter(migrated_url, organization, guest_id, "member")

        added, removed, assigned = await asyncio.gather(
            client.post(
                f"{WORKSPACES}/{team}/members",
                headers=owner,
                json={"user_id": guest_id, "role": "viewer"},
            ),
            client.delete(f"{ORGANIZATIONS}/{organization}/members/{guest_id}", headers=owner),
            client.post(
                f"{ORGANIZATIONS}/{organization}/teams/{team}/members",
                headers=owner,
                json={"user_id": guest_id},
            ),
        )

        assert removed.status_code == 204, removed.text
        assert added.status_code in {201, 409}, added.text
        assert assigned.status_code in {200, 409}, assigned.text
        assert guest_id not in await team_members(client, owner, team)
