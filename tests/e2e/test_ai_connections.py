from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from dishka import Scope
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.application.capabilities.assistant import AssistantModelGate
from src.app.application.common.ports.ai_models import ProbeOutcome
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, GenerationSettings
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from tests.ai_doubles import fake_chat_model
from tests.conftest import settings_for
from tests.e2e.chat_model_setup import allowed
from tests.e2e.test_ai_assignments import CANNED, assign, open_transactions, probing, provider_in
from tests.e2e.test_ai_providers import SEALING_KEY
from tests.e2e.test_assistant_gate import chat, crew_of
from tests.e2e.test_fleet import team
from tests.e2e.test_pull import PLAYBOOKS
from tests.e2e.test_workspaces import WORKSPACES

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
        settings.model_copy(
            update={
                "ai": AiSettings(_env_file=None, PROVIDER_KEY=SEALING_KEY),
                "generation": GenerationSettings(_env_file=None, GENERATION_PROVIDER="fake"),
            }
        )
    )


class Peak:
    def __init__(self, engine: AsyncEngine) -> None:
        self.now = 0
        self.highest = 0
        event.listen(engine.sync_engine.pool, "checkout", self._out)
        event.listen(engine.sync_engine.pool, "checkin", self._in)

    def _out(self, *_: Any) -> None:
        self.now += 1
        self.highest = max(self.highest, self.now)

    def _in(self, *_: Any) -> None:
        self.now -= 1

    def reset(self) -> None:
        self.highest = self.now


async def test_resolving_a_model_never_asks_the_pool_for_a_second_connection(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    peak = Peak(await app.state.dishka_container.get(AsyncEngine))
    calls = [
        client.build_request("GET", f"/api/v1/generation?workspace={workspace}", headers=owner),
        client.build_request("GET", f"{WORKSPACES}/{workspace}/ai/routes", headers=owner),
        client.build_request(
            "POST",
            f"{PLAYBOOKS}/generate",
            headers=owner,
            json={
                "workspace_id": workspace,
                "description": "install nginx",
                "targets": ["ubuntu"],
            },
        ),
    ]

    peaks = []
    for call in calls:
        peak.reset()
        answer = await client.send(call)
        assert answer.status_code == 200, answer.text
        peaks.append(peak.highest)

    assert peaks == [1, 1, 1]


async def test_a_workspace_route_with_a_budget_still_holds_one_connection_at_a_time(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    provider = await provider_in(client, owner, workspace)
    assert (await assign(client, owner, workspace, provider)).status_code == 200
    budget = await client.put(
        f"{WORKSPACES}/{workspace}/ai/budget", headers=owner, json={"monthly_usd": "10.00"}
    )
    assert budget.status_code == 200, budget.text
    monkeypatch.setattr(
        "src.app.infrastructure.ai.model_clients.chat_model", fake_chat_model(CANNED["playbook"])
    )
    peak = Peak(await app.state.dishka_container.get(AsyncEngine))

    peak.reset()
    answer = await client.post(
        f"{PLAYBOOKS}/generate",
        headers=owner,
        json={"workspace_id": workspace, "description": "install nginx", "targets": ["ubuntu"]},
    )

    assert answer.status_code == 200, answer.text
    assert answer.json()["remaining"] is None
    assert peak.highest == 1


async def test_the_model_gateway_holds_no_connection_while_the_model_answers_and_never_two(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await crew_of(client, mailbox, migrated_url)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    provider = await provider_in(client, team.owner.headers, team.workspace)
    await allowed(
        client,
        team.owner.headers,
        team.workspace,
        provider,
        migrated_url,
        input_usd_per_mtok="1",
        output_usd_per_mtok="2",
    )
    budget = await client.put(
        f"{WORKSPACES}/{team.workspace}/ai/budget",
        headers=team.owner.headers,
        json={"monthly_usd": "10.00"},
    )
    assert budget.status_code == 200, budget.text
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    peak = Peak(await app.state.dishka_container.get(AsyncEngine))
    transactions = open_transactions(migrated_url)
    seen: list[tuple[int, object]] = []

    async def during() -> None:
        seen.append((peak.now, await transactions()))

    monkeypatch.setattr(
        "src.app.infrastructure.ai.model_clients.chat_model",
        fake_chat_model({"ok": True}, during=during),
    )

    peak.reset()
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        gate = await scope.get(AssistantModelGate)
        admission = await gate.admit(team.key, session, session)
        reply = await gate.complete(
            admission, {"agent": "fleet", "messages": [{"role": "user", "content": "hi"}]}
        )

    assert reply.input_tokens == 10
    assert seen == [(0, 0)]
    assert peak.highest == 1
