from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_providers import add, app, providers
from tests.e2e.test_fleet import team
from tests.e2e.test_workspaces import WORKSPACES, organization, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

__all__ = ["app"]


async def queued(migrated_url: str) -> list[tuple[object, ...]]:
    return await sql(
        migrated_url,
        "SELECT payload->>'provider_id', dedupe_key FROM tasks WHERE kind = 'ai.refresh_catalog' "
        "AND state = 'queued'",
    )


async def test_a_new_provider_queues_one_refresh_and_a_manual_one_waits_a_minute(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    provider_id = (await add(client, owner, workspace)).json()["id"]
    refresh = f"{providers(workspace)}/{provider_id}/catalog/refresh"

    first = await client.post(refresh, headers=owner)
    second = await client.post(refresh, headers=owner)
    catalog = await client.get(
        f"{WORKSPACES}/{workspace}/ai/catalog", headers=owner, params={"provider_id": provider_id}
    )

    assert first.status_code == 202
    assert (second.status_code, second.json()["error"]["code"]) == (429, "ai_catalog_rate_limited")
    assert await queued(migrated_url) == [(provider_id, f"catalog:{provider_id}")]
    assert catalog.json() == {
        "provider_id": provider_id,
        "refreshed_at": None,
        "outcome": None,
        "complete": False,
        "models": [],
    }


async def test_another_workspaces_provider_is_not_found(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    elsewhere = await organization(client, stranger)
    provider_id = (await add(client, owner, workspace)).json()["id"]

    refreshed = await client.post(
        f"{providers(elsewhere)}/{provider_id}/catalog/refresh", headers=stranger
    )
    browsed = await client.get(
        f"{WORKSPACES}/{elsewhere}/ai/catalog",
        headers=stranger,
        params={"provider_id": provider_id},
    )

    assert (refreshed.status_code, browsed.status_code) == (404, 404)
