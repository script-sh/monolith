"""Which packages differ inside one role (`MACHINE_INSIGHT_PLAN` 13).

Groups by label value; a machine that never sent an inventory is counted apart, never as missing
every package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machines import machine_token

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


async def labelled(
    client: httpx.AsyncClient,
    owner: dict[str, str],
    token: str,
    name: str,
    label: str,
) -> dict[str, Any]:
    found = await enrol(client, token, name)
    changed = await client.patch(
        f"/api/v1/machines/{found['machine_id']}", headers=owner, json={"labels": [label]}
    )
    assert changed.status_code == 200, changed.text
    return found


async def inventory(
    url: str, workspace: str, machine: dict[str, Any], packages: dict[str, str]
) -> None:
    await sql(
        url, "INSERT INTO blobs (hash, size, data) VALUES ('h', 1, 'x') ON CONFLICT DO NOTHING"
    )
    await sql(
        url,
        "INSERT INTO machine_inventories (machine_id, workspace_id, inventory_hash, scanned_at, "
        "duration_ms, counts, errors) "
        f"VALUES ('{machine['machine_id']}', '{workspace}', 'h', now(), 1, '{{}}', '{{}}')",
    )
    for name, version in packages.items():
        await sql(
            url,
            "INSERT INTO machine_inventory_items (machine_id, workspace_id, kind, name, version, "
            "location, detail) "
            f"VALUES ('{machine['machine_id']}', '{workspace}', 'package', '{name}', '{version}', "
            "'', '{}')",
        )


async def test_it_names_the_packages_a_role_disagrees_on_and_counts_a_silent_machine_apart(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = (await machine_token(client, owner, workspace))["token"]
    one = await labelled(client, owner, token, "web-1", "role=web")
    two = await labelled(client, owner, token, "web-2", "role=web")
    silent = await labelled(client, owner, token, "web-3", "role=web")
    db = await labelled(client, owner, token, "db-1", "role=db")
    await inventory(migrated_url, workspace, one, {"curl": "7.0", "nginx": "1.24", "htop": "3"})
    await inventory(migrated_url, workspace, two, {"curl": "7.0", "nginx": "1.18"})
    await inventory(migrated_url, workspace, db, {"curl": "7.0", "postgres": "17"})
    url = f"/api/v1/workspaces/{workspace}/fleet/consistency"

    web = await client.get(url, params={"label": "role", "value": "web"}, headers=owner)
    default = await client.get(url, params={"label": "role"}, headers=owner)
    nothing = await client.get(url, params={"label": "role", "value": "cache"}, headers=owner)
    stranger = await client.get(url, params={"label": "role"})

    body = web.json()
    assert web.status_code == 200, web.text
    assert [(g["value"], g["machines"]) for g in body["groups"]] == [("web", 2), ("db", 1)]
    assert [m["name"] for m in body["machines"]] == ["web-1", "web-2"]
    assert body["without_inventory"] == 1 and silent["machine_id"] not in str(body["machines"])
    rows = {row["name"]: row for row in body["rows"]}
    assert sorted(rows) == ["htop", "nginx"] and "curl" not in rows
    assert rows["nginx"]["versions"] == {one["machine_id"]: "1.24", two["machine_id"]: "1.18"}
    assert rows["htop"]["versions"][two["machine_id"]] is None
    assert default.json()["value"] == "web"
    assert nothing.json()["rows"] == [] and nothing.json()["machines"] == []
    assert stranger.status_code == 401
