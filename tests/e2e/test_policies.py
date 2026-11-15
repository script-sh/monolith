"""Workspace policies, link limits and the activity log over HTTP (`POLICIES_SPEC.md`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import bearer, new_token, sql
from tests.e2e.test_machines import machine_token
from tests.e2e.test_pull import PLAYBOOKS, package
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

VERSIONS = "/api/v1/versions"


async def set_policy(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    workspace_id: str,
    denylist: list[dict[str, str]],
    gate: str = "off",
) -> None:
    saved = await client.put(
        f"{WORKSPACES}/{workspace_id}/policy",
        headers=headers,
        json={"denylist": denylist, "analysis_gate": gate},
    )
    assert saved.status_code == 200, saved.text


async def workspace_rule(
    client: httpx.AsyncClient, headers: dict[str, str], workspace_id: str, mode: str, cidr: str
) -> None:
    added = await client.post(
        f"{WORKSPACES}/{workspace_id}/ip-rules", headers=headers, json={"mode": mode, "cidr": cidr}
    )
    assert added.status_code == 201, added.text


async def owner_and_team(client: httpx.AsyncClient, mailbox: Mailbox) -> tuple[dict[str, str], str]:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    return owner, await organization(client, owner)


def command(*argv: str) -> dict[str, Any]:
    return {"payload": {"module": "command", "argv": list(argv)}}


async def test_a_workspace_deny_beats_a_playbook_allow_and_every_token(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules",
        headers=owner,
        json={"mode": "allow", "cidr": "127.0.0.0/8"},
    )
    member = (await new_token(client, owner))["token"]
    machine = (await machine_token(client, owner, team))["token"]
    assert (await client.get(f"/pull/{version_id}")).status_code == 200

    await workspace_rule(client, owner, team, "deny", "127.0.0.1/32")

    assert (await client.get(f"/pull/{version_id}")).status_code == 404
    assert (await client.get(f"/pull/{version_id}", headers=bearer(member))).status_code == 404
    assert (await client.get(f"/pull/{version_id}", headers=bearer(machine))).status_code == 404


async def test_a_workspace_allow_opens_a_private_playbook_but_not_past_a_playbook_deny(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    playbook_id, version_id = await team_playbook(client, owner, team, private=True)
    assert (await client.get(f"/pull/{version_id}")).status_code == 404

    await workspace_rule(client, owner, team, "allow", "127.0.0.0/8")
    assert (await client.get(f"/pull/{version_id}")).status_code == 200

    await client.post(
        f"{PLAYBOOKS}/{playbook_id}/ip-rules",
        headers=owner,
        json={"mode": "deny", "cidr": "127.0.0.1/32"},
    )
    assert (await client.get(f"/pull/{version_id}")).status_code == 404


@pytest.mark.parametrize(
    ("rule", "step", "field"),
    [
        ({"kind": "module", "value": "command"}, command("/usr/bin/curl", "-V"), "steps.0"),
        ({"kind": "command", "value": "curl"}, command("/usr/bin/curl", "-V"), "steps.0.argv.0"),
        ({"kind": "package", "value": "telnetd"}, package("telnetd"), "steps.0.name"),
    ],
)
async def test_the_denylist_refuses_a_version_at_publish(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    rule: dict[str, str],
    step: dict[str, Any],
    field: str,
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    await set_policy(client, owner, team, [rule])

    refused = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={"title": "Box", "os_target": "ubuntu", "steps": [step], "workspace_id": team},
    )

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "policy_violation"
    assert [found["field"] for found in refused.json()["error"]["fields"]] == [field]


async def test_removing_a_banned_package_is_never_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    await set_policy(client, owner, team, [{"kind": "package", "value": "telnetd"}])
    removal = {"payload": {"module": "package", "name": "telnetd", "state": "absent"}}

    created = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={"title": "Clean", "os_target": "ubuntu", "steps": [removal], "workspace_id": team},
    )

    assert created.status_code == 201, created.text


async def test_a_new_ban_holds_an_old_version_and_lifting_it_serves_again(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """P4: the ban reaches versions minted before it, and the 403 names the rule."""
    owner, team = await owner_and_team(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)

    await set_policy(client, owner, team, [{"kind": "package", "value": "nginx"}])
    held = await client.get(f"/pull/{version_id}")
    hold = (await client.get(f"{VERSIONS}/{version_id}/hold", headers=owner)).json()

    assert held.status_code == 403
    assert "package nginx (step 1)" in held.text
    assert held.text.startswith("# script.sh:")
    assert (hold["held"], hold["reason"], hold["releasable"]) == (True, "policy", False)

    await set_policy(client, owner, team, [])
    assert (await client.get(f"/pull/{version_id}")).status_code == 200


async def test_a_stranger_to_a_held_private_playbook_still_sees_only_404(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=True)
    await set_policy(client, owner, team, [{"kind": "package", "value": "nginx"}])

    assert (await client.get(f"/pull/{version_id}")).status_code == 404


async def judged(migrated_url: str, version_id: str, verdict: str, status: str) -> None:
    await sql(
        migrated_url,
        "INSERT INTO version_analyses (version_id, status, content_key, attempts, analyzer, "
        f"verdict, findings) VALUES ('{version_id}', '{status}', repeat('a', 64), 1, 'test', "
        f"'{verdict}', '[]') ON CONFLICT (version_id) DO UPDATE SET status = excluded.status, "
        "verdict = excluded.verdict",
    )


@pytest.mark.parametrize(
    ("verdict", "status", "served"),
    [
        ("high", "completed", False),
        ("critical", "completed", False),
        ("medium", "completed", True),
        ("high", "pending", True),
    ],
)
async def test_the_analysis_gate_holds_only_a_completed_verdict_at_its_threshold(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    verdict: str,
    status: str,
    served: bool,
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)
    await set_policy(client, owner, team, [], gate="high")
    await judged(migrated_url, version_id, verdict, status)

    pulled = await client.get(f"/pull/{version_id}")

    assert pulled.status_code == (200 if served else 403)


async def test_a_release_serves_a_held_version_and_withdrawing_it_holds_again(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)
    await set_policy(client, owner, team, [], gate="high")
    await judged(migrated_url, version_id, "high", "completed")
    assert (await client.get(f"/pull/{version_id}")).status_code == 403

    released = await client.post(f"{VERSIONS}/{version_id}/release", headers=owner)
    assert released.status_code == 204, released.text
    assert (await client.get(f"/pull/{version_id}")).status_code == 200
    hold = (await client.get(f"{VERSIONS}/{version_id}/hold", headers=owner)).json()
    assert (hold["held"], hold["released_by"]) == (False, "owner")

    await client.delete(f"{VERSIONS}/{version_id}/release", headers=owner)
    assert (await client.get(f"/pull/{version_id}")).status_code == 403


async def limit(
    client: httpx.AsyncClient, headers: dict[str, str], version_id: str, **body: Any
) -> httpx.Response:
    return await client.put(f"{VERSIONS}/{version_id}/limits", headers=headers, json=body)


async def test_a_one_time_link_serves_once_and_head_spends_nothing(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)
    assert (await limit(client, owner, version_id, max_pulls=1)).status_code == 200

    assert (await client.head(f"/pull/{version_id}")).status_code == 200
    assert (await client.get(f"/pull/{version_id}")).status_code == 200
    second = await client.get(f"/pull/{version_id}")

    assert second.status_code == 410
    assert second.text == "# script.sh: this link has been used up.\n"
    assert (await client.head(f"/pull/{version_id}")).status_code == 410


async def test_a_304_spends_a_use(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner, team = await owner_and_team(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)
    await limit(client, owner, version_id, max_pulls=2)

    first = await client.get(f"/pull/{version_id}")
    cached = await client.get(
        f"/pull/{version_id}", headers={"If-None-Match": first.headers["etag"]}
    )

    assert cached.status_code == 304
    assert (await client.get(f"/pull/{version_id}")).status_code == 410


async def test_an_expired_link_answers_410_and_limits_only_tighten(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)
    soon = datetime.now(UTC) + timedelta(days=1)
    assert (await limit(client, owner, version_id, expires_at=soon.isoformat())).status_code == 200

    later = await limit(
        client, owner, version_id, expires_at=(soon + timedelta(days=1)).isoformat()
    )
    assert later.status_code == 422
    assert later.json()["error"]["code"] == "limits_loosened"

    await sql(
        migrated_url,
        f"UPDATE version_limits SET expires_at = now() - interval '1 second' "
        f"WHERE version_id = '{version_id}'",
    )
    expired = await client.get(f"/pull/{version_id}")
    assert (expired.status_code, expired.text) == (410, "# script.sh: this link has expired.\n")


async def test_a_counted_link_is_refused_when_its_counter_is_down_and_others_still_serve(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    """P9: a limit that fails open is not a limit; an unlimited link never touches it."""
    owner, team = await owner_and_team(client, mailbox)
    _, counted = await team_playbook(client, owner, team, private=False)
    _, free = await team_playbook(client, owner, team, private=False)
    await limit(client, owner, counted, max_pulls=5)

    await sql(
        migrated_url,
        "CREATE FUNCTION counter_down() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'counter down'; END $$",
    )
    await sql(
        migrated_url,
        "CREATE TRIGGER counter_down BEFORE UPDATE ON version_limits "
        "FOR EACH ROW EXECUTE FUNCTION counter_down()",
    )
    try:
        refused = await client.get(f"/pull/{counted}")
        served = await client.get(f"/pull/{free}")
    finally:
        await sql(migrated_url, "DROP TRIGGER counter_down ON version_limits")
        await sql(migrated_url, "DROP FUNCTION counter_down()")

    assert refused.status_code == 503
    assert refused.text.startswith("# script.sh:")
    assert served.status_code == 200


async def test_moving_into_a_workspace_that_bans_it_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    await set_policy(client, owner, team, [{"kind": "package", "value": "nginx"}])
    created = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={"title": "Mine", "os_target": "ubuntu", "steps": [package("nginx")]},
    )

    moved = await client.post(
        f"{PLAYBOOKS}/{created.json()['id']}/move", headers=owner, json={"workspace_id": team}
    )

    assert moved.status_code == 422
    assert moved.json()["error"]["code"] == "policy_violation"


async def test_the_activity_log_records_changes_and_only_admins_read_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)
    editor = await verified(client, mailbox, "editor@example.com", "editor")
    await invite_and_accept(
        client, mailbox, team, owner, editor, email="editor@example.com", role="editor"
    )
    await set_policy(client, owner, team, [{"kind": "module", "value": "raw_shell"}])
    await workspace_rule(client, owner, team, "deny", "198.51.100.0/24")
    refused = await client.post(
        f"{WORKSPACES}/{team}/ip-rules",
        headers=owner,
        json={"mode": "deny", "cidr": "10.0.0.1/8"},
    )

    log = await client.get(f"{WORKSPACES}/{team}/activity", headers=owner)
    hidden = await client.get(f"{WORKSPACES}/{team}/activity", headers=editor)

    assert refused.status_code == 422
    assert [entry["action"] for entry in log.json()["items"]] == [
        "ip_rule.added",
        "policy.changed",
        "member.joined",
        "invitation.sent",
        "assistant.created",
    ]
    assert log.json()["items"][1]["details"]["added"] == [{"kind": "module", "value": "raw_shell"}]
    assert log.json()["items"][0]["actor"] == "owner"
    assert hidden.status_code == 403


async def test_a_misspelt_module_is_refused_rather_than_banning_nothing(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(client, mailbox)

    refused = await client.put(
        f"{WORKSPACES}/{team}/policy",
        headers=owner,
        json={"denylist": [{"kind": "module", "value": "rawshell"}], "analysis_gate": "off"},
    )

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "invalid_policy"
