from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import openai
import pytest

from src.app.application.common.ports.ai_models import ProbeOutcome
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, GenerationSettings
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from tests.ai_doubles import fake_chat_model
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import CANNED, assign, probing, provider_in
from tests.e2e.test_ai_budget import CHAT_MODEL, put_budget
from tests.e2e.test_change_requests import proposer
from tests.e2e.test_fleet import team
from tests.e2e.test_operators import invoke
from tests.e2e.test_workspaces import WORKSPACES, team_playbook

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

ASK = {"description": "install nginx"}


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={
                "ai": AiSettings(_env_file=None, PROVIDER_KEY="ab" * 32),
                "generation": GenerationSettings(_env_file=None, GENERATION_PROVIDER="fake"),
            }
        )
    )


async def assigned(
    client: httpx.AsyncClient,
    owner: dict[str, str],
    workspace: str,
    monkeypatch: pytest.MonkeyPatch,
    purpose: str = "generate",
) -> str:
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    provider = await provider_in(client, owner, workspace)
    made = await assign(client, owner, workspace, provider, purpose=purpose)
    assert made.status_code == 200, made.text
    return provider


async def test_without_an_assignment_an_operator_never_reaches_the_platform_model(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)

    drafted = await invoke(app, made["secret"], "generate_steps", ASK)
    explained = await invoke(app, made["secret"], "explain_version", {"version_id": version})
    usage = await sql(
        migrated_url, f"SELECT count(*) FROM ai_usage WHERE workspace_id = '{workspace}'"
    )

    for refused in (drafted, explained):
        assert refused.error is not None
        assert (refused.error["code"], refused.error["bound"]) == ("ai_unassigned", "ai_assignment")
    assert usage == [(0,)]


async def test_a_draft_can_be_proposed_as_it_came_and_the_call_is_the_operators(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    await assigned(client, owner, workspace, monkeypatch)
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["playbook"]))
    made = await proposer(client, owner, workspace)

    drafted = await invoke(app, made["secret"], "generate_steps", ASK)
    assert drafted.output is not None, drafted.error
    proposed = await invoke(
        app,
        made["secret"],
        "propose_playbook",
        {"title": "Web", "steps": drafted.output["steps"], "rationale": "the web role needs it"},
    )
    rows = await sql(
        migrated_url,
        "SELECT operator_id::text, user_id, purpose FROM ai_usage "
        f"WHERE purpose = 'generate' AND workspace_id = '{workspace}'",
    )

    assert proposed.error is None, proposed.error
    assert rows == [(made["operator"]["id"], None, "generate")]


async def test_a_spent_budget_and_a_disabled_provider_refuse_in_their_own_words(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await assigned(client, owner, workspace, monkeypatch)
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["playbook"]))
    made = await proposer(client, owner, workspace)

    await put_budget(client, owner, workspace, monthly_usd="0.01", daily_usd=None)
    spent = await invoke(app, made["secret"], "generate_steps", ASK)
    await client.patch(
        f"{WORKSPACES}/{workspace}/ai/providers/{provider}", headers=owner, json={"disabled": True}
    )
    off = await invoke(app, made["secret"], "generate_steps", ASK)

    assert spent.error is not None
    assert spent.error["code"] == "ai_budget_exceeded"
    assert off.error is not None
    assert off.error["code"] == "ai_unassigned"


async def test_a_providers_throttle_is_not_the_operators_own_rate_limit(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    await assigned(client, owner, workspace, monkeypatch)
    throttled = openai.RateLimitError(
        "slow",
        response=httpx.Response(
            429,
            headers={"retry-after": "7"},
            request=httpx.Request("POST", "https://llm.test"),
        ),
        body={"error": {"message": "slow"}},
    )
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model({}, failure=throttled))
    made = await proposer(client, owner, workspace)

    answer = await invoke(app, made["secret"], "generate_steps", ASK)

    assert answer.error is not None
    assert (answer.error["code"], answer.error["retry_after"]) == ("ai_rate_limited", 7)


async def test_explaining_respects_the_playbook_list_and_a_cached_answer_costs_nothing(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    await assigned(client, owner, workspace, monkeypatch, "explain")
    monkeypatch.setattr(CHAT_MODEL, fake_chat_model(CANNED["explanation"]))
    allowed, version = await team_playbook(client, owner, workspace, private=True)
    _, outside = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace, playbook_ids=[allowed])

    first = await invoke(app, made["secret"], "explain_version", {"version_id": version})
    again = await invoke(app, made["secret"], "explain_version", {"version_id": version})
    barred = await invoke(app, made["secret"], "explain_version", {"version_id": outside})
    rows = await sql(
        migrated_url,
        f"SELECT count(*) FROM ai_usage WHERE purpose = 'explain' AND workspace_id = '{workspace}'",
    )

    assert first.output is not None, first.error
    assert again.output is not None, again.error
    assert (first.output["cached"], again.output["cached"]) == (False, True)
    assert barred.error is not None
    assert barred.error["code"] == "out_of_scope"
    assert rows == [(1,)]
