from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_assistant_gate import assistant_of, chat, crew_of
from tests.e2e.test_fleet import team
from tests.e2e.test_oauth import github, oauth, oauth_app, via_github
from tests.e2e.test_operators import create
from tests.e2e.test_workspaces import WORKSPACES, organization

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox
    from tests.e2e.test_oauth import GitHub

pytestmark = pytest.mark.integration

__all__ = ["github", "oauth", "oauth_app"]

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "src/app/infrastructure/persistence/migrations/versions/c9a4e7b1d3f5_assistant_operator.py"
)


def backfill_sql() -> str:
    spec = importlib.util.spec_from_file_location("assistant_migration", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    backfill: str = module.BACKFILL
    return backfill


async def live_assistants(migrated_url: str, workspace: str) -> list[tuple[object, ...]]:
    return await sql(
        migrated_url,
        "SELECT id, risk_ceiling, state, created_by_user_id, "
        "limits->>'calls_per_minute', limits->>'open_change_requests' FROM operators "
        f"WHERE workspace_id = '{workspace}' AND kind = 'assistant' AND revoked_at IS NULL",
    )


async def personal_of(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    listing = await client.get(WORKSPACES, headers=headers)
    personal = next(item for item in listing.json()["items"] if item["kind"] == "personal")
    identifier: str = personal["id"]
    return identifier


async def test_every_path_that_opens_a_workspace_opens_it_with_an_assistant(
    client: httpx.AsyncClient,
    oauth: httpx.AsyncClient,
    github: GitHub,
    mailbox: Mailbox,
    migrated_url: str,
) -> None:
    owner, organisation = await team(client, mailbox)
    registered = await personal_of(client, owner)
    signed = await via_github(oauth)
    via_oauth = await personal_of(
        oauth, {"Authorization": f"Bearer {signed.json()['access_token']}"}
    )

    for workspace in (registered, organisation, via_oauth):
        (assistant,) = await live_assistants(migrated_url, workspace)
        assert assistant[1:] == ("propose", "active", None, "60", "5")
    logged = await sql(
        migrated_url,
        "SELECT actor_id FROM workspace_events WHERE action = 'assistant.created' "
        f"AND workspace_id IN ('{registered}', '{organisation}', '{via_oauth}')",
    )
    assert logged == [(None,)] * 3


async def test_the_backfill_adds_exactly_one_per_live_workspace_and_can_run_again(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, live = await team(client, mailbox)
    personal = await personal_of(client, owner)
    dropped = await organization(client, owner)
    switched_off = await organization(client, owner)
    await sql(migrated_url, f"UPDATE workspaces SET deleted_at = now() WHERE id = '{dropped}'")
    off = await client.put(
        f"{WORKSPACES}/{switched_off}/assistant", headers=owner, json={"enabled": False}
    )
    assert off.status_code == 200, off.text
    await sql(
        migrated_url,
        "DELETE FROM operators WHERE kind = 'assistant' AND revoked_at IS NULL "
        f"AND workspace_id IN ('{live}', '{personal}', '{dropped}')",
    )
    await sql(
        migrated_url,
        "DELETE FROM workspace_events WHERE action = 'assistant.created' "
        f"AND workspace_id IN ('{live}', '{personal}', '{dropped}')",
    )

    for _ in range(2):
        await sql(migrated_url, backfill_sql())

    assert len(await live_assistants(migrated_url, live)) == 1
    assert len(await live_assistants(migrated_url, personal)) == 1
    assert await live_assistants(migrated_url, dropped) == []
    assert await live_assistants(migrated_url, switched_off) == []
    created = await sql(
        migrated_url,
        "SELECT workspace_id::text, actor_id FROM workspace_events WHERE action = "
        f"'assistant.created' AND workspace_id IN ('{live}', '{personal}') ORDER BY 1",
    )
    assert created == sorted([(live, None), (personal, None)])
    missing = await sql(
        migrated_url,
        "SELECT count(*) FROM workspaces w WHERE w.deleted_at IS NULL "
        f"AND w.id <> '{switched_off}' AND (SELECT count(*) FROM operators o "
        "WHERE o.workspace_id = w.id AND o.kind = 'assistant' AND o.revoked_at IS NULL) <> 1",
    )
    assert missing == [(0,)]


async def test_the_assistant_is_never_counted_never_collides_and_has_no_keys_to_manage(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    assistant = await assistant_of(migrated_url, workspace)
    await create(client, owner, workspace, name="Assistant")
    for index in range(19):
        await create(client, owner, workspace, name=f"agent-{index}")
    twenty_first = await client.post(
        f"{WORKSPACES}/{workspace}/operators", headers=owner, json={"name": "one-too-many"}
    )
    listing = await client.get(f"{WORKSPACES}/{workspace}/operators", headers=owner)
    made = await client.post(f"/api/v1/operators/{assistant}/keys", headers=owner)
    lifted = await client.delete(
        f"/api/v1/operators/{assistant}/keys/00000000-0000-0000-0000-000000000000", headers=owner
    )
    renamed = await client.patch(
        f"/api/v1/operators/{assistant}", headers=owner, json={"name": "Jarvis"}
    )

    assert twenty_first.status_code == 409
    assert twenty_first.json()["error"]["code"] == "operator_limit"
    items = listing.json()["items"]
    assert sorted(item["kind"] for item in items).count("assistant") == 1
    assert len(items) == 21
    assert (made.status_code, made.json()["error"]["code"]) == (409, "operator_kind")
    assert (lifted.status_code, lifted.json()["error"]["code"]) == (409, "operator_kind")
    assert renamed.status_code == 422


async def test_off_revokes_the_operator_ends_its_chats_and_forgets_its_key_and_on_makes_a_new_one(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    before = await client.get(
        f"{WORKSPACES}/{crew.workspace}/assistant", headers=crew.owner.headers
    )
    first = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    paused = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator, state="paused")
    await sql(
        migrated_url,
        "INSERT INTO assistant.operator_keys (workspace_id, operator_id, sealed) VALUES "
        f"('{crew.workspace}', '{crew.operator}', '\\x00')",
    )

    deleted = await client.delete(f"/api/v1/operators/{crew.operator}", headers=crew.owner.headers)
    after = await client.get(f"{WORKSPACES}/{crew.workspace}/assistant", headers=crew.owner.headers)
    rows = await sql(
        migrated_url,
        "SELECT (SELECT assistant_off FROM workspace_policies WHERE workspace_id = "
        f"'{crew.workspace}'), "
        f"(SELECT state FROM operators WHERE id = '{crew.operator}'), "
        f"(SELECT count(*) FROM operator_keys WHERE operator_id = '{crew.operator}' "
        "AND revoked_at IS NULL), "
        f"(SELECT count(*) FROM assistant.operator_keys WHERE workspace_id = '{crew.workspace}'), "
        f"(SELECT array_agg(state) FROM assistant.sessions WHERE id IN ('{first}', '{paused}'))",
    )
    again = await client.put(
        f"{WORKSPACES}/{crew.workspace}/assistant",
        headers=crew.owner.headers,
        json={"enabled": True},
    )
    off_again = await client.put(
        f"{WORKSPACES}/{crew.workspace}/assistant",
        headers=crew.owner.headers,
        json={"enabled": False},
    )

    assert before.json()["enabled"] is True
    assert before.json()["operator_id"] == crew.operator
    assert before.json()["usable"] is False
    assert before.json()["source"] == "none"
    assert deleted.status_code == 204
    assert after.json()["enabled"] is False
    assert after.json()["operator_id"] is None
    assert rows[0][:4] == (True, "revoked", 0, 0)
    assert rows[0][4] == ["ended", "ended"]
    assert again.json()["enabled"] is True
    assert again.json()["operator_id"] not in (None, crew.operator)
    assert off_again.json()["enabled"] is False
    assert await live_assistants(migrated_url, crew.workspace) == []


async def test_only_an_admin_turns_it_off_and_a_viewer_may_look(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "viewer", "editor")
    viewer, editor = crew.members["viewer0"], crew.members["editor1"]

    seen = await client.get(f"{WORKSPACES}/{crew.workspace}/assistant", headers=viewer.headers)
    by_viewer = await client.put(
        f"{WORKSPACES}/{crew.workspace}/assistant", headers=viewer.headers, json={"enabled": False}
    )
    by_editor = await client.put(
        f"{WORKSPACES}/{crew.workspace}/assistant", headers=editor.headers, json={"enabled": False}
    )

    assert seen.status_code == 200
    assert by_viewer.status_code == 403
    assert by_editor.status_code == 403
    assert len(await live_assistants(migrated_url, crew.workspace)) == 1


async def test_a_personal_workspace_lists_tunes_and_pauses_its_assistant_like_any_operator(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, _ = await team(client, mailbox)
    personal = await personal_of(client, owner)
    assistant = await assistant_of(migrated_url, personal)

    listing = await client.get(f"{WORKSPACES}/{personal}/operators", headers=owner)
    tuned = await client.patch(
        f"/api/v1/operators/{assistant}",
        headers=owner,
        json={"risk_ceiling": "read", "selector": "env=prod"},
    )
    paused = await client.post(f"/api/v1/operators/{assistant}/pause", headers=owner)
    resumed = await client.post(f"/api/v1/operators/{assistant}/resume", headers=owner)
    external = await client.post(
        f"{WORKSPACES}/{personal}/operators", headers=owner, json={"name": "mine"}
    )
    status: Any = (await client.get(f"{WORKSPACES}/{personal}/assistant", headers=owner)).json()

    assert [item["kind"] for item in listing.json()["items"]] == ["assistant"]
    assert (tuned.json()["risk_ceiling"], tuned.json()["selector"]) == ("read", {"env": "prod"})
    assert paused.json()["state"] == "paused"
    assert resumed.json()["state"] == "active"
    assert external.status_code == 201
    assert status["operator_id"] == assistant


async def test_purging_a_workspace_takes_its_chats_its_operator_and_its_sealed_key(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    await sql(
        migrated_url,
        "INSERT INTO assistant.operator_keys (workspace_id, operator_id, sealed) VALUES "
        f"('{crew.workspace}', '{crew.operator}', '\\x00')",
    )

    await sql(migrated_url, f"DELETE FROM workspaces WHERE id = '{crew.workspace}'")

    remaining = await sql(
        migrated_url,
        "SELECT (SELECT count(*) FROM assistant.sessions WHERE workspace_id = "
        f"'{crew.workspace}'), (SELECT count(*) FROM assistant.operator_keys WHERE "
        f"workspace_id = '{crew.workspace}'), (SELECT count(*) FROM operators WHERE "
        f"workspace_id = '{crew.workspace}')",
    )
    assert remaining == [(0, 0, 0)]
