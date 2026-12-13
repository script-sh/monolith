"""One wallet (`ORGANIZATIONS_SPEC.md` D11-D17): an organisation owner holds the providers, every
team of it reads them, a team that moves in brings its own and keeps every reference, and a team
that detaches leaves with none."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeResult
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import assign, assignments, provider_in
from tests.e2e.test_ai_providers import LONG_KEY, SEALING_KEY, providers
from tests.e2e.test_organizations import (
    ORGANIZATIONS,
    create_organization,
    create_team,
    enter,
    person,
)
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, organization, verified

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(update={"ai": AiSettings(_env_file=None, PROVIDER_KEY=SEALING_KEY)})
    )


@pytest.fixture(autouse=True)
def probe_says_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    async def probe(self: LangChainProviderProbe, target: Any, key: str) -> ProbeResult:
        return ProbeResult(ProbeOutcome.OK, 5, "pong", None, None)

    monkeypatch.setattr(LangChainProviderProbe, "probe", probe)


def org_providers(organization_id: str) -> str:
    return f"{ORGANIZATIONS}/{organization_id}/ai/providers"


async def org_provider(
    client: httpx.AsyncClient, headers: dict[str, str], organization_id: str, **body: Any
) -> str:
    created = await client.post(
        org_providers(organization_id),
        headers=headers,
        json={"kind": "openrouter", "name": "OpenRouter", "api_key": LONG_KEY, **body},
    )
    assert created.status_code == 201, created.text
    assert created.json()["organization_id"] == organization_id
    return str(created.json()["id"])


async def test_a_team_moving_in_keeps_every_reference_and_only_a_clashing_name_is_renamed(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    editor = await verified(client, mailbox, "editor@example.com", "editor")
    organization_id = await create_organization(client, owner)
    team = await organization(client, owner)
    wallet = await org_provider(client, owner, organization_id)
    clashing = await provider_in(client, owner, team)
    distinct = await provider_in(client, owner, team, name="Local")
    assert (await assign(client, owner, team, clashing)).status_code == 200
    await sql(
        migrated_url,
        "INSERT INTO ai_chat_models (id, workspace_id, provider_id, model, is_default) "
        f"VALUES (gen_random_uuid(), '{team}', '{clashing}', 'vendor/m1', false)",
    )
    await invite_and_accept(
        client, mailbox, team, owner, editor, email="editor@example.com", role="editor"
    )
    pending = await client.post(
        f"{WORKSPACES}/{team}/invitations",
        headers=owner,
        json={"email": "late@example.com", "role": "viewer"},
    )
    assert pending.status_code == 201, pending.text

    moved = await client.post(f"{ORGANIZATIONS}/{organization_id}/teams/{team}/move", headers=owner)

    assert moved.status_code == 200, moved.text
    assert moved.json()["organization"]["id"] == organization_id
    rows = await sql(
        migrated_url,
        "SELECT id::text, name, workspace_id::text, organization_id::text FROM ai_providers",
    )
    assert {row[0] for row in rows} == {wallet, clashing, distinct}
    assert all(row[2] is None and row[3] == organization_id for row in rows)
    names = {str(row[0]): str(row[1]) for row in rows}
    assert names[wallet] == "OpenRouter"
    assert names[clashing] == f"OpenRouter ({clashing[:8]})"
    assert names[distinct] == "Local"
    assignment = await client.get(assignments(team), headers=owner)
    assert [item["provider_id"] for item in assignment.json()["items"]] == [clashing]
    listed = await client.get(providers(team), headers=owner)
    assert {item["id"] for item in listed.json()["items"]} == {wallet, clashing, distinct}
    entry = await sql(
        migrated_url,
        f"SELECT count(*) FROM ai_chat_models WHERE workspace_id = '{team}' "
        f"AND provider_id = '{clashing}'",
    )
    assert entry == [(1,)]
    members = await sql(
        migrated_url,
        f"SELECT u.username, m.role FROM organization_members m JOIN users u ON u.id = m.user_id "
        f"WHERE m.organization_id = '{organization_id}' ORDER BY u.username",
    )
    assert members == [("editor", "member"), ("owner", "owner")]
    open_invitations = await sql(
        migrated_url,
        f"SELECT count(*) FROM workspace_invitations WHERE workspace_id = '{team}' "
        "AND accepted_at IS NULL AND revoked_at IS NULL",
    )
    assert open_invitations == [(0,)]
    logged = await sql(
        migrated_url,
        "SELECT details->'renamed'->0->>'new' FROM organization_events "
        "WHERE action = 'team.moved_in'",
    )
    assert logged == [(f"OpenRouter ({clashing[:8]})",)]
    again = await client.post(f"{ORGANIZATIONS}/{organization_id}/teams/{team}/move", headers=owner)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "team_in_organization")


async def test_a_move_needs_the_team_owner_as_well_as_the_organisation_owner(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization_id = await create_organization(client, owner)
    other, other_id = await person(client, "other")
    await enter(migrated_url, organization_id, other_id, "owner")
    team = await organization(client, owner)

    refused = await client.post(
        f"{ORGANIZATIONS}/{organization_id}/teams/{team}/move", headers=other
    )

    assert refused.status_code == 403
    still = await sql(migrated_url, f"SELECT organization_id FROM workspaces WHERE id = '{team}'")
    assert still == [(None,)]


@pytest.mark.parametrize("platform_row_kept", [True, False])
async def test_detaching_leaves_exactly_one_default_even_when_the_platform_row_was_removed(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, platform_row_kept: bool
) -> None:
    """N1: the platform row is created with every team but an admin may have removed it."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization_id = await create_organization(client, owner)
    team = await create_team(client, owner, organization_id)
    wallet = await org_provider(client, owner, organization_id)
    assert (await assign(client, owner, team, wallet)).status_code == 200
    drop_platform = (
        "UPDATE ai_chat_models SET is_default = false"
        if platform_row_kept
        else "DELETE FROM ai_chat_models"
    )
    await sql(
        migrated_url,
        f"{drop_platform} WHERE workspace_id = '{team}' AND provider_id IS NULL",
    )
    await sql(
        migrated_url,
        "INSERT INTO ai_chat_models (id, workspace_id, provider_id, model, is_default) "
        f"VALUES (gen_random_uuid(), '{team}', '{wallet}', 'vendor/m1', true)",
    )
    owner_id = (await sql(migrated_url, "SELECT id FROM users WHERE username = 'owner'"))[0][0]
    await sql(migrated_url, f"DELETE FROM workspace_members WHERE workspace_id = '{team}'")

    refused = await client.post(
        f"{ORGANIZATIONS}/{organization_id}/teams/{team}/detach", headers=owner
    )

    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "team_without_owner")
    unchanged = await sql(
        migrated_url,
        f"SELECT (SELECT organization_id::text FROM workspaces WHERE id = '{team}'), "
        f"(SELECT count(*) FROM ai_assignments WHERE workspace_id = '{team}'), "
        f"(SELECT count(*) FROM ai_chat_models WHERE workspace_id = '{team}' "
        "AND provider_id IS NOT NULL)",
    )
    assert unchanged == [(organization_id, 1, 1)]

    granted = await client.post(
        f"{ORGANIZATIONS}/{organization_id}/teams/{team}/members",
        headers=owner,
        json={"user_id": owner_id},
    )
    assert granted.status_code == 200, granted.text
    detached = await client.post(
        f"{ORGANIZATIONS}/{organization_id}/teams/{team}/detach", headers=owner
    )

    assert detached.status_code == 200, detached.text
    assert detached.json() == {"removed_chat_models": 1, "removed_assignments": 1}
    after = await sql(
        migrated_url,
        f"SELECT (SELECT organization_id FROM workspaces WHERE id = '{team}'), "
        f"(SELECT count(*) FROM ai_assignments WHERE workspace_id = '{team}'), "
        f"(SELECT count(*) FROM ai_chat_models WHERE workspace_id = '{team}' AND is_default), "
        f"(SELECT count(*) FROM ai_chat_models WHERE workspace_id = '{team}' "
        "AND is_default AND provider_id IS NULL), "
        f"(SELECT count(*) FROM ai_providers WHERE id = '{wallet}' "
        f"AND organization_id = '{organization_id}')",
    )
    assert after == [(None, 0, 1, 1, 1)]
    assert (await client.get(providers(team), headers=owner)).json() == {"items": []}


async def test_only_the_owner_writes_the_wallet_and_every_probe_of_one_key_shares_one_limit(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization_id = await create_organization(client, owner)
    team = await create_team(client, owner, organization_id)
    admin, admin_id = await person(client, "dana")
    await enter(migrated_url, organization_id, admin_id, "admin")
    wallet = await org_provider(client, owner, organization_id)
    one = f"{org_providers(organization_id)}/{wallet}"

    by_admin = [
        await client.get(org_providers(organization_id), headers=admin),
        await client.post(
            org_providers(organization_id),
            headers=admin,
            json={"kind": "openai", "name": "Mine", "api_key": LONG_KEY},
        ),
        await client.patch(one, headers=admin, json={"name": "x"}),
        await client.delete(one, headers=admin),
        await client.post(f"{one}/test", headers=admin, json={"model": "m"}),
        await client.post(f"{one}/catalog/refresh", headers=admin),
    ]
    assert [answer.status_code for answer in by_admin] == [200, 403, 403, 403, 403, 202]

    on_team_path = f"{providers(team)}/{wallet}"
    refused = [
        await client.post(
            providers(team),
            headers=owner,
            json={"kind": "openai", "name": "Mine", "api_key": LONG_KEY},
        ),
        await client.patch(on_team_path, headers=owner, json={"name": "x"}),
        await client.delete(on_team_path, headers=owner),
        await client.post(f"{on_team_path}/test", headers=owner, json={"model": "m"}),
    ]
    assert [answer.status_code for answer in refused] == [409, 409, 409, 409]
    assert {answer.json()["error"]["code"] for answer in refused} == {"organization_managed"}
    seen_by_team = await client.get(providers(team), headers=owner)
    assert [item["id"] for item in seen_by_team.json()["items"]] == [wallet]

    tested = await client.post(f"{one}/test", headers=owner, json={"model": "m"})
    assert tested.status_code == 200, tested.text
    assert (await assign(client, owner, team, wallet)).status_code == 200
    usage = await sql(
        migrated_url,
        f"SELECT workspace_id::text, organization_id::text FROM ai_usage "
        f"WHERE provider_id = '{wallet}' ORDER BY workspace_id NULLS FIRST",
    )
    assert usage == [(None, organization_id), (team, None)]

    for _ in range(8):
        assert (
            await client.post(f"{one}/test", headers=owner, json={"model": "m"})
        ).status_code == 200
    limited = await assign(client, owner, team, wallet, purpose="explain")
    assert (limited.status_code, limited.json()["error"]["code"]) == (429, "ai_test_rate_limited")


async def test_a_move_in_and_a_test_of_the_same_provider_settle_without_a_deadlock(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both paths lock the team row before the provider row (A3), so they only wait."""
    owner = await verified(client, mailbox, "owner@example.com", "owner")
    organization_id = await create_organization(client, owner)
    team = await organization(client, owner)
    mine = await provider_in(client, owner, team)
    entered, release = asyncio.Event(), asyncio.Event()

    async def probe(self: LangChainProviderProbe, target: Any, key: str) -> ProbeResult:
        entered.set()
        await release.wait()
        return ProbeResult(ProbeOutcome.OK, 5, "pong", None, None)

    monkeypatch.setattr(LangChainProviderProbe, "probe", probe)
    testing = asyncio.create_task(
        client.post(f"{providers(team)}/{mine}/test", headers=owner, json={"model": "m"})
    )
    await asyncio.wait_for(entered.wait(), 10)
    moving = asyncio.create_task(
        client.post(f"{ORGANIZATIONS}/{organization_id}/teams/{team}/move", headers=owner)
    )
    await asyncio.sleep(0.2)
    release.set()
    tested, moved = await asyncio.wait_for(asyncio.gather(testing, moving), 30)

    assert (tested.status_code, moved.status_code) == (200, 200)
    owned = await sql(
        migrated_url, f"SELECT organization_id::text FROM ai_providers WHERE id = '{mine}'"
    )
    assert owned == [(organization_id,)]
