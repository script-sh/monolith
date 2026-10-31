"""Notification channels and the events that feed them over HTTP (`NOTIFICATIONS_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_workspaces import (
    WORKSPACES,
    invite_and_accept,
    organization,
    team_playbook,
    verified,
)

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

FAILED = "status=failed&step=1&total=1&exit=100&seconds=12&os=debian-12"
OK = "status=ok&step=1&total=1&exit=0&seconds=3&os=ubuntu-24.04"


async def channel(
    client: httpx.AsyncClient, headers: dict[str, str], team: str, **body: Any
) -> httpx.Response:
    return await client.post(f"{WORKSPACES}/{team}/channels", headers=headers, json=body)


async def queued(migrated_url: str) -> list[tuple[object, ...]]:
    return await sql(
        migrated_url,
        "SELECT n.event, c.kind FROM notification_deliveries d "
        "JOIN notifications n ON n.id = d.notification_id "
        "JOIN notification_channels c ON c.id = d.channel_id ORDER BY d.id",
    )


@pytest.mark.parametrize(
    ("target", "reason"),
    [
        ("http://hooks.example.com/in", "plain http"),
        ("https://127.0.0.1/in", "loopback"),
        ("https://10.0.0.5/in", "private"),
        ("https://169.254.169.254/latest/meta-data", "cloud metadata"),
    ],
)
async def test_a_webhook_that_could_reach_the_platform_s_own_network_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, target: str, reason: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)

    refused = await channel(
        client, owner, team, kind="webhook", target=target, events=["run.failed"]
    )

    assert refused.status_code == 422, reason
    assert refused.json()["error"]["code"] == "invalid_channel"


async def test_email_goes_only_to_a_member(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)

    stranger = await channel(
        client, owner, team, kind="email", target="someone@else.example", events=["run.failed"]
    )
    member = await channel(
        client, owner, team, kind="email", target="owner@example.com", events=["run.failed"]
    )

    assert stranger.status_code == 422
    assert member.status_code == 201
    assert member.json()["secret"] is None


async def test_the_secret_is_shown_once_and_only_admins_see_channels(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    editor = await verified(client, mailbox, "editor@example.com", "editor")
    team = await organization(client, owner)
    await invite_and_accept(
        client, mailbox, team, owner, editor, email="editor@example.com", role="editor"
    )

    created = await channel(
        client,
        owner,
        team,
        kind="webhook",
        target="https://hooks.example.com/in",
        events=["run.failed"],
    )
    listed = (await client.get(f"{WORKSPACES}/{team}/channels", headers=owner)).json()["items"]

    assert created.json()["secret"].startswith("whsec_")
    assert "secret" not in listed[0]
    assert (await client.get(f"{WORKSPACES}/{team}/channels", headers=editor)).status_code == 403
    assert (await client.get(f"{WORKSPACES}/{team}/deliveries", headers=editor)).status_code == 403


async def test_events_fan_out_to_the_channels_that_asked_for_them(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    member = await verified(client, mailbox, "member@example.com", "member")
    team = await organization(client, owner)
    await channel(
        client,
        owner,
        team,
        kind="webhook",
        target="https://hooks.example.com/in",
        events=["run.failed", "run.drift"],
    )
    await channel(
        client, owner, team, kind="email", target="owner@example.com", events=["member.joined"]
    )
    _, version_id = await team_playbook(client, owner, team, private=False)

    await client.post(f"/pull/{version_id}/runs?{OK}")
    await client.post(f"/pull/{version_id}/runs?{FAILED}")
    await client.post(f"/pull/{version_id}/runs?status=clean&step=1&total=1&exit=0&seconds=1")
    await client.post(
        f"/pull/{version_id}/runs?status=drift&step=1&total=1&exit=3&seconds=1&drifted=1"
    )
    await invite_and_accept(
        client, mailbox, team, owner, member, email="member@example.com", role="viewer"
    )

    assert await queued(migrated_url) == [
        ("run.failed", "webhook"),
        ("run.drift", "webhook"),
        ("member.joined", "email"),
    ]


async def test_a_refused_change_queues_nothing(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    """N3: the notification is part of the change's transaction."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    await channel(
        client, owner, team, kind="email", target="owner@example.com", events=["member.removed"]
    )
    me = (await client.get("/api/v1/users/me", headers=owner)).json()["id"]

    left = await client.delete(f"{WORKSPACES}/{team}/members/{me}", headers=owner)

    assert left.json()["error"]["code"] == "last_owner"
    assert await queued(migrated_url) == []


async def test_a_test_notification_goes_to_one_channel_and_shows_in_the_log(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    team = await organization(client, owner)
    first = await channel(
        client, owner, team, kind="email", target="owner@example.com", events=["run.failed"]
    )
    await channel(
        client,
        owner,
        team,
        kind="webhook",
        target="https://hooks.example.com/in",
        events=["run.failed"],
    )

    tested = await client.post(
        f"{WORKSPACES}/{team}/channels/{first.json()['id']}/test", headers=owner
    )
    log = (await client.get(f"{WORKSPACES}/{team}/deliveries", headers=owner)).json()["items"]

    assert tested.status_code == 202
    assert [(item["event"], item["kind"], item["status"]) for item in log] == [
        ("test", "email", "pending")
    ]
