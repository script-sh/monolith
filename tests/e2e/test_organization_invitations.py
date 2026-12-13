"""Organisation invitations over HTTP (`ORGANIZATIONS_SPEC.md` D8, CP9): the organisation
membership always applies, the team grant is a courtesy that is skipped and never lowers a role,
and nothing is half-written when an accept is refused."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_organizations import (
    ORGANIZATIONS,
    WORKSPACES,
    create_organization,
    create_team,
    enter,
    team_members,
)
from tests.e2e.test_workspaces import member_id, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

ACCEPT = "/api/v1/organization-invitations/accept"
INSPECT = "/api/v1/organization-invitations/inspect"


async def invite(
    client: httpx.AsyncClient, headers: dict[str, str], organization: str, **body: object
) -> httpx.Response:
    return await client.post(
        f"{ORGANIZATIONS}/{organization}/invitations", headers=headers, json=body
    )


async def crowd(migrated_url: str, organization: str, size: int, team: str | None = None) -> None:
    """Fills the organisation (and a team) with throwaway members, as rows."""
    await sql(
        migrated_url,
        f"INSERT INTO users (email) SELECT 'filler' || n || '@example.com' "
        f"FROM generate_series(1, {size}) AS n",
    )
    await sql(
        migrated_url,
        f"INSERT INTO organization_members (organization_id, user_id, role) "
        f"SELECT '{organization}', id, 'member' FROM users WHERE email LIKE 'filler%'",
    )
    if team is not None:
        await sql(
            migrated_url,
            f"INSERT INTO workspace_members (workspace_id, user_id, role) "
            f"SELECT '{team}', id, 'viewer' FROM users WHERE email LIKE 'filler%'",
        )


async def test_only_the_invited_verified_address_joins_and_ranks_and_replacement_hold(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization = await create_organization(client, owner)
    admin = await verified(client, mailbox, "adam@example.com", "adam")
    await enter(migrated_url, organization, await member_id(client, admin), "admin")
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    invitee = await verified(client, mailbox, "invitee@example.com", "invitee")

    assert (
        await invite(client, admin, organization, email="x@example.com", role="admin")
    ).status_code == 403
    assert (
        await invite(client, owner, organization, email="x@example.com", role="owner")
    ).status_code == 403
    first = await invite(client, admin, organization, email="invitee@example.com", role="member")
    assert first.status_code == 201, first.text
    stale = mailbox.last_token()
    second = await invite(client, owner, organization, email="invitee@example.com", role="admin")
    assert second.status_code == 201, second.text
    live = mailbox.last_token()

    assert (await client.post(ACCEPT, headers=invitee, json={"token": stale})).status_code == 404
    refused = await client.post(ACCEPT, headers=stranger, json={"token": live})
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "invitation_mismatch")
    members = await sql(migrated_url, "SELECT count(*) FROM organization_members")
    assert members == [(2,)]

    preview = await client.post(INSPECT, headers=invitee, json={"token": live})
    assert preview.json()["organization_name"] == "Acme"
    accepted = await client.post(ACCEPT, headers=invitee, json={"token": live})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["organization"]["role"] == "admin"
    assert accepted.json()["team_granted"] is False
    assert (await client.post(ACCEPT, headers=invitee, json={"token": live})).status_code == 404
    pending = await client.get(f"{ORGANIZATIONS}/{organization}/invitations", headers=owner)
    assert pending.json()["items"] == []


async def test_a_team_grant_is_skipped_when_the_team_is_archived_purged_or_full(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization = await create_organization(client, owner)
    archived = await create_team(client, owner, organization, "Archived")
    purged = await create_team(client, owner, organization, "Purged")
    full = await create_team(client, owner, organization, "Full")
    open_team = await create_team(client, owner, organization, "Open")
    people = {}
    tokens = {}
    for name, team in (
        ("anna", archived),
        ("pete", purged),
        ("fred", full),
        ("olga", open_team),
    ):
        people[name] = await verified(client, mailbox, f"{name}@example.com", name)
        sent = await invite(
            client,
            owner,
            organization,
            email=f"{name}@example.com",
            role="member",
            team={"workspace_id": team, "role": "editor"},
        )
        assert sent.status_code == 201, sent.text
        tokens[name] = mailbox.last_token()
    await crowd(migrated_url, organization, 99, team=full)
    assert (
        await client.delete(f"{ORGANIZATIONS}/{organization}/teams/{archived}", headers=owner)
    ).status_code == 204
    await sql(migrated_url, f"DELETE FROM workspaces WHERE id = '{purged}'")

    results = {
        name: (await client.post(ACCEPT, headers=people[name], json={"token": tokens[name]})).json()
        for name in people
    }

    assert [results[name]["team_granted"] for name in ("anna", "pete", "fred", "olga")] == [
        False,
        False,
        False,
        True,
    ]
    assert results["pete"]["team_id"] is None
    for name in people:
        assert results[name]["organization"]["role"] == "member"
    assert await team_members(client, owner, open_team) >= {await member_id(client, people["olga"])}
    in_full = await sql(
        migrated_url,
        f"SELECT count(*) FROM workspace_members WHERE workspace_id = '{full}'",
    )
    assert in_full == [(100,)]


async def test_a_person_already_in_the_team_keeps_a_higher_role_and_needs_no_room(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    """N2: a role raise adds no row, so a full team does not refuse it, and a lower invited
    role never lowers the one they hold."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization = await create_organization(client, owner)
    team = await create_team(client, owner, organization)
    alice = await verified(client, mailbox, "alice@example.com", "alice")
    alice_id = await member_id(client, alice)
    sent = await invite(
        client,
        owner,
        organization,
        email="alice@example.com",
        role="admin",
        team={"workspace_id": team, "role": "viewer"},
    )
    assert sent.status_code == 201, sent.text
    token = mailbox.last_token()
    await enter(migrated_url, organization, alice_id, "member")
    granted = await client.post(
        f"{ORGANIZATIONS}/{organization}/teams/{team}/members",
        headers=owner,
        json={"user_id": alice_id, "role": "editor"},
    )
    assert granted.status_code == 200, granted.text
    await crowd(migrated_url, organization, 98, team=team)

    accepted = await client.post(ACCEPT, headers=alice, json={"token": token})

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["team_granted"] is True
    assert accepted.json()["organization"]["role"] == "member"
    role = await sql(
        migrated_url,
        f"SELECT role FROM workspace_members "
        f"WHERE workspace_id = '{team}' AND user_id = {alice_id}",
    )
    assert role == [("editor",)]
    assert (await client.get(f"{WORKSPACES}/{team}", headers=alice)).status_code == 200


async def test_an_accept_at_the_organisation_cap_writes_nothing_and_leaves_the_link_pending(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization = await create_organization(client, owner)
    team = await create_team(client, owner, organization)
    bob = await verified(client, mailbox, "bob@example.com", "bob")
    sent = await invite(
        client,
        owner,
        organization,
        email="bob@example.com",
        role="member",
        team={"workspace_id": team, "role": "editor"},
    )
    assert sent.status_code == 201, sent.text
    token = mailbox.last_token()
    await crowd(migrated_url, organization, 499)

    refused = await client.post(ACCEPT, headers=bob, json={"token": token})

    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "invitation_limit")
    written = await sql(
        migrated_url,
        f"SELECT (SELECT count(*) FROM organization_members "
        f"WHERE organization_id = '{organization}'), "
        f"(SELECT count(*) FROM workspace_members WHERE workspace_id = '{team}'), "
        f"(SELECT count(*) FROM organization_invitations WHERE accepted_at IS NOT NULL)",
    )
    assert written == [(500, 1, 0)]
    over = await invite(client, owner, organization, email="late@example.com", role="member")
    assert over.status_code == 409


async def test_a_revoked_link_and_a_deleted_organisation_are_not_found(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization = await create_organization(client, owner)
    dora = await verified(client, mailbox, "dora@example.com", "dora")
    erin = await verified(client, mailbox, "erin@example.com", "erin")
    first = await invite(client, owner, organization, email="dora@example.com", role="member")
    revoked_token = mailbox.last_token()
    await invite(client, owner, organization, email="erin@example.com", role="member")
    deleted_token = mailbox.last_token()

    revoked = await client.delete(
        f"{ORGANIZATIONS}/{organization}/invitations/{first.json()['id']}", headers=owner
    )
    assert revoked.status_code == 204
    assert (
        await client.delete(f"{ORGANIZATIONS}/{organization}", headers=owner)
    ).status_code == 204

    assert (
        await client.post(ACCEPT, headers=dora, json={"token": revoked_token})
    ).status_code == 404
    assert (
        await client.post(ACCEPT, headers=erin, json={"token": deleted_token})
    ).status_code == 404
    assert (
        await client.post(INSPECT, headers=erin, json={"token": deleted_token})
    ).status_code == 404
    assert [w["kind"] for w in (await client.get(WORKSPACES, headers=erin)).json()["items"]] == [
        "personal"
    ]
