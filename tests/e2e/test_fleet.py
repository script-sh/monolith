"""The fleet over HTTP (`FLEET_SPEC.md`): enrolment, credentials, heartbeat, labels."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_machines import RUN, machine_token, machines, pull_status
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

ENROL = "/api/v1/agent/enroll"
HEARTBEAT = "/api/v1/agent/heartbeat"


def facts(**overrides: Any) -> dict[str, Any]:
    return {
        "schema": 1,
        "hostname": "web-1",
        "os": {"id": "debian", "version_id": "12"},
        "arch": "x86_64",
        "packages": {"manager": "apt", "items": {"nginx": "1.22.1-9"}},
        "services": [{"name": "nginx", "active": True, "enabled": True}],
        "collected_at": "2026-11-01T12:00:00Z",
        **overrides,
    }


async def enrol(client: httpx.AsyncClient, token: str, name: str, *labels: str) -> dict[str, Any]:
    enrolled = await client.post(
        ENROL,
        headers=bearer(token),
        json={"name": name, "labels": list(labels), "facts": facts(hostname=name)},
    )
    assert enrolled.status_code == 201, enrolled.text
    body: dict[str, Any] = enrolled.json()
    return body


async def team(client: httpx.AsyncClient, mailbox: Mailbox) -> tuple[dict[str, str], str]:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    return owner, await organization(client, owner)


async def test_enrolment_needs_a_live_machine_token(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    revoked = await machine_token(client, owner, workspace, name="old")
    await client.delete(f"{WORKSPACES}/{workspace}/machine-tokens/{revoked['id']}", headers=owner)

    enrolled = await enrol(client, token["token"], "web-1")
    refused = await client.post(ENROL, headers=bearer(revoked["token"]), json={"name": "x"})
    anonymous = await client.post(ENROL, json={"name": "x"})
    stored = await sql(
        migrated_url, f"SELECT credential_hash FROM machines WHERE id = '{enrolled['machine_id']}'"
    )

    listed = await client.get(f"{WORKSPACES}/{workspace}/machines", headers=owner)
    assert [m["online"] for m in listed.json()["items"]] == [True]
    assert enrolled["credential"].startswith("ssmc_")
    assert enrolled["credential"] not in str(stored)
    assert refused.status_code == 401
    assert anonymous.status_code == 401


async def test_a_machine_pulls_within_its_token_and_two_machines_are_two_rows(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """E3, E6: the token's scope decides, and fifty servers are fifty rows, not one."""
    owner, workspace = await team(client, mailbox)
    chosen, chosen_version = await team_playbook(client, owner, workspace, private=True)
    _, other_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace, playbook_ids=[chosen])
    first = await enrol(client, token["token"], "web-1")
    second = await enrol(client, token["token"], "web-2")

    for machine in (first, second):
        assert await pull_status(client, chosen_version, machine["credential"]) == 200
        reported = await client.post(
            f"/pull/{chosen_version}/runs?{RUN}", headers=bearer(machine["credential"])
        )
        assert reported.status_code == 204
    outside = await pull_status(client, other_version, first["credential"])
    rows = await machines(client, owner, chosen)

    assert outside == 404
    assert sorted(row["token_name"] for row in rows) == ["web-1", "web-2"]
    assert {row["identity"] for row in rows} == {
        f"host:{first['machine_id']}",
        f"host:{second['machine_id']}",
    }


async def test_revoking_the_machine_or_its_token_closes_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """E4: revoking a token still closes every door it opened, indirect ones included."""
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    kept = await enrol(client, token["token"], "kept")
    gone = await enrol(client, token["token"], "gone")

    await client.delete(f"/api/v1/machines/{gone['machine_id']}", headers=owner)
    revoked_machine = (
        await pull_status(client, version, gone["credential"]),
        (await client.post(HEARTBEAT, headers=bearer(gone["credential"]), json={})).status_code,
    )
    still_open = await pull_status(client, version, kept["credential"])
    await client.delete(f"{WORKSPACES}/{workspace}/machine-tokens/{token['id']}", headers=owner)
    revoked_token = (
        await pull_status(client, version, kept["credential"]),
        (await client.post(HEARTBEAT, headers=bearer(kept["credential"]), json={})).status_code,
    )

    assert revoked_machine == (404, 401)
    assert still_open == 200
    assert revoked_token == (404, 401)


async def test_a_heartbeat_records_the_machine_and_is_throttled(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")
    credential = bearer(machine["credential"])

    first = await client.post(
        HEARTBEAT,
        headers=credential,
        json={"agent_version": "1.4.0", "facts": facts(os={"id": "alpine", "version_id": "3.22"})},
    )
    second = await client.post(HEARTBEAT, headers=credential, json={})
    detail = (await client.get(f"/api/v1/machines/{machine['machine_id']}", headers=owner)).json()

    assert first.status_code == 204, first.text
    assert second.status_code == 429
    assert (detail["online"], detail["agent_version"], detail["os"]) == (
        True,
        "1.4.0",
        "alpine 3.22",
    )
    assert detail["facts"]["packages"]["items"] == {"nginx": "1.22.1-9"}


async def test_a_protocol_2_heartbeat_gets_an_answer_and_an_old_one_still_gets_204(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    old = await enrol(client, token["token"], "old-1")
    new = await enrol(client, token["token"], "new-1")

    legacy = await client.post(HEARTBEAT, headers=bearer(old["credential"]), json={})
    answered = await client.post(
        HEARTBEAT,
        headers=bearer(new["credential"]),
        json={
            "protocol": 2,
            "heartbeat_seconds": 30,
            "boot_id": "0b1c2d3e-0000-4000-8000-000000000001",
            "capabilities": ["metrics", "teleport", "metrics", "reboot"],
            "facts": facts(
                schema=2,
                listening=[{"proto": "tcp", "address": "0.0.0.0", "port": 22, "public": True}],
            ),
        },
    )
    stored = await sql(
        migrated_url,
        "SELECT agent_protocol, heartbeat_seconds, agent_capabilities, boot_id "
        f"FROM machines WHERE id = '{new['machine_id']}'",
    )

    assert legacy.status_code == 204 and legacy.content == b""
    assert answered.status_code == 200, answered.text
    assert answered.json()["facts_schema"] == 2
    assert stored == [(2, 30, ["metrics", "reboot"], "0b1c2d3e-0000-4000-8000-000000000001")]


async def test_online_in_the_list_follows_the_same_rule_as_the_machine(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    quick = await enrol(client, token["token"], "quick-1")
    slow = await enrol(client, token["token"], "slow-1")
    await sql(
        migrated_url,
        "UPDATE machines SET heartbeat_seconds = 30, last_seen_at = now() - interval '2 minutes' "
        f"WHERE id = '{quick['machine_id']}'",
    )
    await sql(
        migrated_url,
        "UPDATE machines SET heartbeat_seconds = NULL, last_seen_at = now() - interval '2 minutes' "
        f"WHERE id = '{slow['machine_id']}'",
    )

    async def names(status: str) -> list[str]:
        listed = await client.get(
            f"{WORKSPACES}/{workspace}/machines?status={status}", headers=owner
        )
        return [item["name"] for item in listed.json()["items"]]

    detail = {
        name: (await client.get(f"/api/v1/machines/{m['machine_id']}", headers=owner)).json()[
            "online"
        ]
        for name, m in (("quick-1", quick), ("slow-1", slow))
    }

    assert await names("online") == ["slow-1"]
    assert await names("offline") == ["quick-1"]
    assert detail == {"quick-1": False, "slow-1": True}


async def test_a_heartbeat_cadence_that_would_stretch_the_window_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")

    refused = await client.post(
        HEARTBEAT,
        headers=bearer(machine["credential"]),
        json={"protocol": 2, "heartbeat_seconds": 86400},
    )

    assert refused.status_code == 422


async def test_facts_outside_the_schema_are_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """E10-E11: bounded, and nothing beyond what the schema names."""
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)

    extra = await client.post(
        ENROL,
        headers=bearer(token["token"]),
        json={"name": "web-1", "facts": facts(environment={"AWS_SECRET": "x"})},
    )
    too_many = await client.post(
        ENROL,
        headers=bearer(token["token"]),
        json={
            "name": "web-1",
            "facts": facts(
                packages={"manager": "apt", "items": {f"p{i}": "1" for i in range(10_001)}}
            ),
        },
    )

    assert (extra.status_code, extra.json()["error"]["code"]) == (422, "invalid_facts")
    assert (too_many.status_code, too_many.json()["error"]["code"]) == (422, "invalid_facts")


async def test_a_selector_matches_every_pair_and_only_an_admin_relabels(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    token = await machine_token(client, owner, workspace)
    web_prod = await enrol(client, token["token"], "web-prod", "role=web", "env=prod")
    await enrol(client, token["token"], "web-stage", "role=web", "env=stage")
    await enrol(client, token["token"], "db-prod", "role=db", "env=prod")

    listed = await client.get(
        f"{WORKSPACES}/{workspace}/machines",
        headers=viewer,
        params={"selector": "role=web,env=prod"},
    )
    refused = await client.patch(
        f"/api/v1/machines/{web_prod['machine_id']}", headers=viewer, json={"labels": []}
    )
    relabelled = await client.patch(
        f"/api/v1/machines/{web_prod['machine_id']}",
        headers=owner,
        json={"labels": ["role=web", "env=stage"]},
    )
    duplicate = await client.patch(
        f"/api/v1/machines/{web_prod['machine_id']}",
        headers=owner,
        json={"labels": ["role=web", "role=db"]},
    )

    assert [item["name"] for item in listed.json()["items"]] == ["web-prod"]
    assert refused.status_code == 403
    assert relabelled.json()["labels"] == {"env": "stage", "role": "web"}
    assert duplicate.status_code == 422


async def test_a_machine_names_its_own_labels_only_when_its_token_allows_and_enrolment_is_throttled(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """T6: a server holding a plain token could enrol as `env=prod` and be picked by every prod
    selector; and nothing slowed a burst of enrolments from one address."""
    owner, workspace = await team(client, mailbox)
    plain = await machine_token(client, owner, workspace, agent_labels=False)
    trusted = await machine_token(client, owner, workspace, name="trusted")

    dropped = await enrol(client, plain["token"], "web-1", "env=prod")
    kept = await enrol(client, trusted["token"], "web-2", "env=prod")
    listed = await client.get(f"{WORKSPACES}/{workspace}/machines?selector=env=prod", headers=owner)
    burst = [
        await client.post(
            ENROL,
            headers=bearer(plain["token"]),
            json={"name": f"burst-{n}", "facts": facts(hostname=f"burst-{n}")},
        )
        for n in range(9)
    ]

    assert plain["agent_labels"] is False
    assert (dropped["labels"], kept["labels"]) == ([], ["env=prod"])
    assert [machine["name"] for machine in listed.json()["items"]] == ["web-2"]
    assert [response.status_code for response in burst] == [201] * 8 + [429]
    assert "retry-after" in burst[-1].headers
