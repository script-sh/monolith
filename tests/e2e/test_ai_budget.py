from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
import openai
import pytest

from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeResult
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, GenerationSettings
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from tests.ai_doubles import fake_chat_model
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import CANNED, assign, assignments, probing, provider_in
from tests.e2e.test_ai_providers import SEALING_KEY, providers
from tests.e2e.test_fleet import team
from tests.e2e.test_pull import PLAYBOOKS
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, verified

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

CHAT_MODEL = "src.app.infrastructure.ai.model_clients.chat_model"
PRICES = {"input_usd_per_mtok": "2.5", "output_usd_per_mtok": "10"}


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={
                "ai": AiSettings(_env_file=None, PROVIDER_KEY=SEALING_KEY),
                "generation": GenerationSettings(_env_file=None, GENERATION_PROVIDER="fake"),
            }
        )
    )


def budget_url(workspace: str) -> str:
    return f"{WORKSPACES}/{workspace}/ai/budget"


async def put_budget(
    client: httpx.AsyncClient, headers: dict[str, str], workspace: str, **body: Any
) -> httpx.Response:
    return await client.put(budget_url(workspace), headers=headers, json=body)


async def generate(
    client: httpx.AsyncClient, headers: dict[str, str], workspace: str
) -> httpx.Response:
    return await client.post(
        f"{PLAYBOOKS}/generate",
        headers=headers,
        json={"workspace_id": workspace, "description": "install nginx", "targets": ["ubuntu"]},
    )


async def assigned_openrouter(
    client: httpx.AsyncClient, owner: dict[str, str], workspace: str, **extra: Any
) -> str:
    provider = await provider_in(client, owner, workspace)
    assert (await assign(client, owner, workspace, provider, **extra)).status_code == 200
    return provider


async def test_only_an_admin_reads_or_sets_a_budget_or_its_usage(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    statuses = []
    for role in ("viewer", "editor"):
        member = await verified(client, mailbox, f"{role}@example.com", role)
        await invite_and_accept(
            client, mailbox, workspace, owner, member, email=f"{role}@example.com", role=role
        )
        statuses += [
            (await client.get(budget_url(workspace), headers=member)).status_code,
            (await put_budget(client, member, workspace, monthly_usd="5")).status_code,
            (await client.get(f"{WORKSPACES}/{workspace}/ai/usage", headers=member)).status_code,
        ]

    assert statuses == [403] * 6
    assert (await client.get(budget_url(workspace), headers=owner)).json() == {
        "monthly_usd": None,
        "daily_usd": None,
        "spent_month_usd": "0",
        "spent_today_usd": "0",
        "held_usd": "0",
    }


@pytest.mark.parametrize("amount", ["0", "0.001", "1000000.01", "-3"])
async def test_a_budget_outside_cents_and_the_range_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, amount: str
) -> None:
    owner, workspace = await team(client, mailbox)

    refused = await put_budget(client, owner, workspace, daily_usd=amount)

    assert refused.status_code == 422
    assert refused.json()["error"]["fields"][0]["field"] == "daily_usd"


async def test_a_budget_round_trips_and_two_nulls_remove_it(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    await assigned_openrouter(client, owner, workspace)

    set_ = await put_budget(client, owner, workspace, monthly_usd="20.50", daily_usd="2")
    removed = await put_budget(client, owner, workspace, monthly_usd=None, daily_usd=None)
    stored = await client.get(budget_url(workspace), headers=owner)

    assert (Decimal(set_.json()["monthly_usd"]), Decimal(set_.json()["daily_usd"])) == (
        Decimal("20.50"),
        Decimal(2),
    )
    assert removed.status_code == 200
    assert stored.json()["monthly_usd"] is None


async def test_a_budget_and_an_assignment_without_a_cost_source_cannot_exist_together(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    provider = await provider_in(
        client, owner, workspace, kind="openai", name="OpenAI", api_key="sk-0123456789abcdefghij"
    )

    assert (await assign(client, owner, workspace, provider)).status_code == 200
    unmeasured = await put_budget(client, owner, workspace, monthly_usd="5")
    half = await assign(client, owner, workspace, provider, input_usd_per_mtok="2")
    priced = await assign(client, owner, workspace, provider, **PRICES)
    allowed = await put_budget(client, owner, workspace, monthly_usd="5")
    cleared = await assign(client, owner, workspace, provider)
    listed = await client.get(assignments(workspace), headers=owner)
    removed = await put_budget(client, owner, workspace, monthly_usd=None)
    cleared_again = await assign(client, owner, workspace, provider)

    assert (unmeasured.status_code, unmeasured.json()["error"]["code"]) == (
        422,
        "ai_budget_needs_cost",
    )
    assert half.status_code == 422
    assert Decimal(priced.json()["input_usd_per_mtok"]) == Decimal("2.5")
    assert allowed.status_code == 200
    assert (cleared.status_code, cleared.json()["error"]["code"]) == (422, "ai_budget_needs_cost")
    assert Decimal(listed.json()["items"][0]["output_usd_per_mtok"]) == Decimal(10)
    assert (removed.status_code, cleared_again.status_code) == (200, 200)


async def test_a_generation_leaves_a_row_for_the_workspace_and_the_person_and_a_budget_counts_it(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    provider = await assigned_openrouter(client, owner, workspace)
    await put_budget(client, owner, workspace, monthly_usd="10", daily_usd="10")
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["playbook"]))

    answered = await generate(client, owner, workspace)
    rows = await sql(
        migrated_url,
        "SELECT u.workspace_id::text, u.user_id = (SELECT id FROM users WHERE username = 'owner'), "
        "u.purpose, u.source, u.provider_id::text, u.cost_usd, u.cost_estimated, u.outcome, "
        "u.input_tokens, u.output_tokens FROM ai_usage u "
        f"WHERE u.purpose <> 'test' AND u.workspace_id = '{workspace}'",
    )
    held = await sql(
        migrated_url, f"SELECT count(*) FROM ai_reservations WHERE workspace_id = '{workspace}'"
    )
    spent = (await client.get(budget_url(workspace), headers=owner)).json()
    usage = (await client.get(f"{WORKSPACES}/{workspace}/ai/usage", headers=owner)).json()

    assert answered.status_code == 200, answered.text
    assert rows == [
        (
            workspace,
            True,
            "generate",
            "workspace",
            provider,
            Decimal("0.010000"),
            False,
            "ok",
            10,
            5,
        )
    ]
    assert held == [(0,)]
    assert (Decimal(spent["spent_month_usd"]), Decimal(spent["held_usd"])) == (
        Decimal("0.01"),
        Decimal(0),
    )
    assert [(line["purpose"], line["calls"], line["unknown_cost_calls"]) for line in usage["items"]]
    assert Decimal(usage["total_cost_usd"]) == Decimal("0.01")


async def test_a_call_over_the_budget_is_a_402_that_leaves_no_row_and_no_draft(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    await assigned_openrouter(client, owner, workspace)
    await put_budget(client, owner, workspace, monthly_usd="0.01")
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["playbook"]))

    refused = await generate(client, owner, workspace)

    assert (refused.status_code, refused.json()["error"]["code"]) == (402, "ai_budget_exceeded")
    assert await sql(
        migrated_url,
        f"SELECT count(*) FROM ai_usage WHERE workspace_id = '{workspace}' AND purpose <> 'test'",
    ) == [(0,)]
    assert await sql(
        migrated_url, f"SELECT count(*) FROM ai_reservations WHERE workspace_id = '{workspace}'"
    ) == [(0,)]


async def test_a_budget_with_no_cost_source_refuses_the_call(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    provider = await provider_in(
        client, owner, workspace, kind="openai", name="OpenAI", api_key="sk-0123456789abcdefghij"
    )
    await assign(client, owner, workspace, provider, **PRICES)
    await put_budget(client, owner, workspace, monthly_usd="5")
    await sql(
        migrated_url,
        "UPDATE ai_assignments SET input_usd_per_mtok = NULL, output_usd_per_mtok = NULL",
    )
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["playbook"]))

    refused = await generate(client, owner, workspace)

    assert (refused.status_code, refused.json()["error"]["code"]) == (402, "ai_cost_unknown")


async def test_a_real_call_moves_the_provider_status_and_a_success_lifts_only_down(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    await assigned_openrouter(client, owner, workspace)
    await sql(migrated_url, "UPDATE ai_providers SET status = 'down'")
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["playbook"]))

    await generate(client, owner, workspace)
    lifted = await sql(migrated_url, "SELECT status, last_used_at IS NOT NULL FROM ai_providers")
    rejected = openai.AuthenticationError(
        "no",
        response=httpx.Response(401, request=httpx.Request("POST", "https://x.test")),
        body=None,
    )
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["playbook"], failure=rejected))
    refused = await generate(client, owner, workspace)
    marked = await sql(migrated_url, "SELECT status, last_error FROM ai_providers")
    outcomes = await sql(
        migrated_url,
        f"SELECT outcome FROM ai_usage WHERE workspace_id = '{workspace}' "
        "AND purpose = 'generate' ORDER BY at",
    )

    assert lifted == [("ok", True)]
    assert (refused.status_code, refused.json()["error"]["code"]) == (503, "ai_invalid_key")
    assert marked == [("invalid", "invalid_key")]
    assert outcomes == [("ok",), ("invalid_key",)]


async def test_a_provider_test_is_recorded_and_its_cost_counts_toward_the_budget(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    provider = await assigned_openrouter(client, owner, workspace)
    await put_budget(client, owner, workspace, monthly_usd="10")
    before = await sql(
        migrated_url,
        f"SELECT count(*) FROM ai_usage WHERE workspace_id = '{workspace}' AND purpose = 'test'",
    )

    async def costly(self: LangChainProviderProbe, target: Any, key: str) -> ProbeResult:
        return ProbeResult(ProbeOutcome.OK, 5, "pong", Decimal("0.012"), None, 20, 4)

    monkeypatch.setattr(LangChainProviderProbe, "probe", costly)
    tested = await client.post(
        f"{providers(workspace)}/{provider}/test", headers=owner, json={"model": "vendor/m"}
    )
    rows = await sql(
        migrated_url,
        "SELECT purpose, source, cost_usd, input_tokens, outcome, "
        "user_id IS NOT NULL FROM ai_usage "
        f"WHERE workspace_id = '{workspace}' AND purpose = 'test' AND cost_usd IS NOT NULL",
    )
    spent = (await client.get(budget_url(workspace), headers=owner)).json()

    assert tested.status_code == 200
    assert before == [(1,)]
    assert rows == [("test", "workspace", Decimal("0.012000"), 20, "ok", True)]
    assert Decimal(spent["spent_month_usd"]) == Decimal("0.012")
