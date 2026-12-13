from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeResult
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from tests.e2e.chat_model_setup import chat_models, listed
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import app, assign, provider_in
from tests.e2e.test_ai_providers import providers
from tests.e2e.test_fleet import team
from tests.e2e.test_workspaces import WORKSPACES

if TYPE_CHECKING:
    import httpx

    from src.app.application.common.ports.ai_models import ProbeTarget
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

__all__ = ["app"]


def agent_probe(outcome: ProbeOutcome, seen: list[bool]) -> Any:
    async def probe_agent(
        self: LangChainProviderProbe,
        target: ProbeTarget,
        key: str,
        *,
        forced_tools: bool,
        tools: bool = True,
        effort: bool = False,
    ) -> ProbeResult:
        seen.append(forced_tools)
        return ProbeResult(outcome, 5, "pong", None, None)

    return probe_agent


async def post(
    client: httpx.AsyncClient, owner: dict[str, str], workspace: str, **body: Any
) -> httpx.Response:
    return await client.post(chat_models(workspace), headers=owner, json=body)


def code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def test_a_model_is_added_only_from_the_catalogue_and_unknown_tool_support_is_tested(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    await listed(migrated_url, provider, "vendor/no-tools", tool_calling="false")
    await listed(migrated_url, provider, "vendor/silent", tool_calling="NULL")
    seen: list[bool] = []
    monkeypatch.setattr(
        LangChainProviderProbe, "probe_agent", agent_probe(ProbeOutcome.NO_TOOL_CALLS, seen)
    )

    absent = await post(client, owner, workspace, provider_id=provider, model="vendor/absent")
    no_tools = await post(
        client, owner, workspace, provider_id=provider, model="vendor/no-tools", tool_calling=True
    )
    unstated = await post(client, owner, workspace, provider_id=provider, model="vendor/silent")
    failed = await post(
        client, owner, workspace, provider_id=provider, model="vendor/silent", tool_calling=True
    )
    monkeypatch.setattr(LangChainProviderProbe, "probe_agent", agent_probe(ProbeOutcome.OK, seen))
    added = await post(
        client, owner, workspace, provider_id=provider, model="vendor/silent", tool_calling=True
    )
    again = await post(client, owner, workspace, provider_id=provider, model="vendor/silent")
    items = (await client.get(chat_models(workspace), headers=owner)).json()["items"]

    assert code(absent) == (422, "ai_model_not_in_catalog")
    assert code(no_tools) == (422, "ai_model_no_tools")
    assert code(unstated) == (422, "ai_model_needs_details")
    assert unstated.json()["error"]["fields"][0]["field"] == "tool_calling"
    assert code(failed) == (422, "ai_test_failed")
    assert added.status_code == 201, added.text
    assert (added.json()["tool_calling"], added.json()["is_default"]) == (True, False)
    assert code(again) == (409, "ai_chat_model_exists")
    assert seen == [True, True]
    assert [(item["source"], item["is_default"]) for item in items] == [
        ("platform", True),
        ("workspace", False),
    ]


async def test_the_agent_assignment_moved_and_the_default_is_removed_last(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    await listed(migrated_url, provider)
    moved = await assign(client, owner, workspace, provider, "agent")
    own = (await post(client, owner, workspace, provider_id=provider, model="vendor/m1")).json()
    platform = (await client.get(chat_models(workspace), headers=owner)).json()["items"][0]

    refused = await client.delete(f"{chat_models(workspace)}/{platform['id']}", headers=owner)
    made = await client.put(
        f"{chat_models(workspace)}/default", headers=owner, json={"entry_id": own["id"]}
    )
    dropped = await client.delete(f"{chat_models(workspace)}/{platform['id']}", headers=owner)
    twice = await client.delete(f"{chat_models(workspace)}/{platform['id']}", headers=owner)
    last = await client.delete(f"{chat_models(workspace)}/{own['id']}", headers=owner)
    status = (await client.get(f"{WORKSPACES}/{workspace}/assistant", headers=owner)).json()

    assert code(moved) == (422, "ai_purpose_moved")
    assert code(refused) == (409, "ai_chat_model_is_default")
    assert made.json()["is_default"] is True
    assert (dropped.status_code, twice.status_code, last.status_code) == (204, 204, 204)
    assert (status["usable"], status["models"], status["default_model"]) == (False, [], None)


async def test_a_listed_price_that_disappears_is_reported_and_blocks_a_budget(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    created = await client.post(
        providers(workspace),
        headers=owner,
        json={"kind": "openai", "name": "OpenAI", "api_key": "sk-openai-0123456789abcdef"},
    )
    provider = created.json()["id"]
    await listed(migrated_url, provider, "gpt-x", prices=("2.5", "10"))
    assert (
        await post(client, owner, workspace, provider_id=provider, model="gpt-x")
    ).status_code == 201
    budget_url = f"{WORKSPACES}/{workspace}/ai/budget"
    priced_budget = await client.put(budget_url, headers=owner, json={"monthly_usd": "5"})
    await sql(
        migrated_url,
        "UPDATE ai_model_catalog SET input_usd_per_mtok = NULL, output_usd_per_mtok = NULL, "
        f"price_source = NULL WHERE provider_id = '{provider}'",
    )
    status = (await client.get(f"{WORKSPACES}/{workspace}/assistant", headers=owner)).json()
    await client.put(budget_url, headers=owner, json={"monthly_usd": None, "daily_usd": None})
    unpriced_budget = await client.put(budget_url, headers=owner, json={"monthly_usd": "5"})

    assert priced_budget.status_code == 200, priced_budget.text
    assert [
        (model["source"], model["usable"], model["unavailable_reason"])
        for model in status["models"]
    ] == [("platform", True, None), ("workspace", False, "price")]
    assert code(unpriced_budget) == (422, "ai_budget_needs_cost")


async def test_a_provider_on_the_list_stays_while_a_legacy_agent_row_goes_with_it(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    listed_provider = await provider_in(client, owner, workspace)
    legacy_provider = await provider_in(client, owner, workspace, name="Legacy")
    await listed(migrated_url, listed_provider)
    await post(client, owner, workspace, provider_id=listed_provider, model="vendor/m1")
    await sql(
        migrated_url,
        "INSERT INTO ai_assignments (workspace_id, purpose, provider_id, model, updated_at) "
        f"VALUES ('{workspace}', 'agent', '{legacy_provider}', 'm', now())",
    )

    kept = await client.delete(f"{providers(workspace)}/{listed_provider}", headers=owner)
    gone = await client.delete(f"{providers(workspace)}/{legacy_provider}", headers=owner)

    assert code(kept) == (409, "ai_provider_in_use")
    assert gone.status_code == 204
    assert await sql(migrated_url, "SELECT count(*) FROM ai_assignments") == [(0,)]


async def test_stated_effort_is_tested_only_when_the_catalogue_does_not_say(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    await listed(migrated_url, provider, "vendor/denied", effort="false")
    await listed(migrated_url, provider, "vendor/unproven", effort="NULL")
    await sql(
        migrated_url,
        "UPDATE ai_model_catalog SET effort_style = 'reasoning' "
        f"WHERE provider_id = '{provider}' AND model = 'vendor/unproven'",
    )
    asked: list[tuple[bool, bool]] = []

    async def probe_agent(
        self: LangChainProviderProbe,
        target: ProbeTarget,
        key: str,
        *,
        forced_tools: bool,
        tools: bool = True,
        effort: bool = False,
    ) -> ProbeResult:
        asked.append((tools, effort))
        return ProbeResult(ProbeOutcome.OK, 5, "pong", None, None)

    monkeypatch.setattr(LangChainProviderProbe, "probe_agent", probe_agent)

    denied = await post(
        client, owner, workspace, provider_id=provider, model="vendor/denied", effort=True
    )
    proven = await post(
        client, owner, workspace, provider_id=provider, model="vendor/unproven", effort=True
    )

    assert code(denied) == (422, "ai_effort_unsupported")
    assert proven.status_code == 201, proven.text
    assert proven.json()["efforts"] == ["low", "medium", "high"]
    assert asked == [(False, True)]
