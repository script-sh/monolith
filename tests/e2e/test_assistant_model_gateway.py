from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import contextmanager
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx
from redis.asyncio import Redis

from src.app.application.ai.budget import priced_estimate
from src.app.application.common.ports.ai_models import ProbeOutcome
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, AssistantSettings, GenerationSettings
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from src.app.mcp.app import create as mcp_app
from tests.ai_doubles import fake_chat_model
from tests.e2e.chat_model_setup import allowed
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import probing, provider_in
from tests.e2e.test_ai_providers import SEALING_KEY
from tests.e2e.test_assistant_gate import Crew, chat, crew_of
from tests.e2e.test_mcp_transport import Running, mcp_settings
from tests.e2e.test_operators import create
from tests.e2e.test_workspaces import WORKSPACES

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI

    from src.app.core.config.settings import Settings
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

PLATFORM = "https://platform.test/v1"
COMPLETIONS = f"{PLATFORM}/chat/completions"
INPUT_PRICE = Decimal(1)
OUTPUT_PRICE = Decimal(2)
ANSWER = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 0,
    "model": "gpt-4o-mini",
    "choices": [
        {
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": "Done."},
        }
    ],
    "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
}
ACTUAL_COST = Decimal("0.0002")
MESSAGES = [{"role": "user", "content": "list my machines"}]


def gateway_settings(
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    *,
    fallback: bool = True,
    limit: str = "0.50",
) -> Settings:
    settings: Settings = mcp_settings(migrated_url, redis_endpoint)
    settings.ai = AiSettings(
        _env_file=None,
        PROVIDER_KEY=SEALING_KEY,
        PLATFORM_AI_FALLBACK_AGENT=fallback,
        PLATFORM_AI_INPUT_USD_PER_MTOK=INPUT_PRICE,
        PLATFORM_AI_OUTPUT_USD_PER_MTOK=OUTPUT_PRICE,
    )
    settings.generation = GenerationSettings(
        _env_file=None,
        GENERATION_PROVIDER="openai",
        GENERATION_API_KEY="sk-platform-test-key",
        GENERATION_BASE_URL=PLATFORM,
    )
    settings.assistant = AssistantSettings(_env_file=None, ASSISTANT_DAILY_LIMIT_USD=limit)
    return settings


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    return create_app(gateway_settings(migrated_url, redis_endpoint))


class Provider:
    def __init__(self, route: respx.Route) -> None:
        self.route = route

    @property
    def calls(self) -> int:
        return int(self.route.call_count)


@pytest.fixture
def provider() -> Iterator[Provider]:
    with respx.mock(assert_all_called=False) as router:
        router.route(host="127.0.0.1").pass_through()
        yield Provider(router.post(COMPLETIONS).respond(json=ANSWER))


@pytest.fixture
def gateway(
    app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int], provider: Provider
) -> Iterator[Running]:
    with Running(mcp_app(gateway_settings(migrated_url, redis_endpoint))) as running:
        yield running


@contextmanager
def serving(
    migrated_url: str, redis_endpoint: tuple[str, int], **options: Any
) -> Iterator[Running]:
    with Running(mcp_app(gateway_settings(migrated_url, redis_endpoint, **options))) as running:
        yield running


async def ask(
    running: Running,
    key: str,
    session: uuid.UUID | str | None,
    lease: uuid.UUID | str | None = None,
    **body: Any,
) -> httpx.Response:
    headers = {"Authorization": f"Bearer {key}"}
    if session is not None:
        headers["X-Assistant-Session"] = str(session)
        headers["X-Assistant-Lease"] = str(lease or session)
    payload = {"agent": "fleet", "messages": MESSAGES, **body}
    async with httpx.AsyncClient(timeout=20) as http:
        return await http.post(
            f"http://127.0.0.1:{running.port}/assistant/model", json=payload, headers=headers
        )


def error_code(answer: httpx.Response) -> str:
    return str(answer.json()["error"]["code"])


async def chat_row(migrated_url: str, session: uuid.UUID) -> tuple[Any, ...]:
    rows = await sql(
        migrated_url,
        "SELECT state, pause_reason, spent_usd, spent_input_tokens, spent_output_tokens "
        f"FROM assistant.sessions WHERE id = '{session}'",
    )
    return rows[0]


async def usage_rows(migrated_url: str, workspace: str) -> list[tuple[Any, ...]]:
    return await sql(
        migrated_url,
        "SELECT session_id, agent, user_id, operator_id, source, purpose, cost_usd, "
        f"input_tokens, output_tokens, outcome FROM ai_usage WHERE workspace_id = '{workspace}' "
        "AND purpose = 'agent'",
    )


def allowance_key(user_id: int) -> str:
    from datetime import UTC, datetime

    return f"ai:allowance:{user_id}:{datetime.now(UTC).strftime('%Y%m%d')}"


async def redis_value(redis_endpoint: tuple[str, int], key: str) -> str | None:
    host, port = redis_endpoint
    client: Redis = Redis(host=host, port=port, decode_responses=True)
    try:
        value = await client.get(key)
        return None if value is None else str(value)
    finally:
        await client.aclose()


async def set_redis(redis_endpoint: tuple[str, int], key: str, value: int) -> None:
    host, port = redis_endpoint
    client: Redis = Redis(host=host, port=port, decode_responses=True)
    try:
        await client.set(key, value)
    finally:
        await client.aclose()


async def crew(client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str) -> Crew:
    return await crew_of(client, mailbox, migrated_url)


async def test_an_external_key_gets_403_and_nothing_is_sent_or_metered(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    external = await create(client, team.owner.headers, team.workspace, risk_ceiling="act")

    answers = [
        await ask(gateway, external["secret"], given, agent=agent)
        for given in (None, session, uuid.uuid4())
        for agent in ("fleet", "no-such-agent")
    ]

    assert [(a.status_code, error_code(a)) for a in answers] == [(403, "operator_kind")] * 6
    assert provider.calls == 0
    assert await usage_rows(migrated_url, team.workspace) == []
    assert (await chat_row(migrated_url, session))[0] == "active"


async def test_frozen_paused_stopped_and_deleted_chats_send_nothing_and_pause_where_the_spec_says(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    owner = team.owner

    frozen_chat = await chat(migrated_url, team.workspace, owner.id, team.operator)
    await client.put(
        f"{WORKSPACES}/{team.workspace}/operators/frozen",
        headers=owner.headers,
        json={"frozen": True},
    )
    frozen = await ask(gateway, team.key, frozen_chat)
    await client.put(
        f"{WORKSPACES}/{team.workspace}/operators/frozen",
        headers=owner.headers,
        json={"frozen": False},
    )

    paused_chat = await chat(migrated_url, team.workspace, owner.id, team.operator)
    await client.post(f"/api/v1/operators/{team.operator}/pause", headers=owner.headers)
    paused = await ask(gateway, team.key, paused_chat)
    await client.post(f"/api/v1/operators/{team.operator}/resume", headers=owner.headers)

    stopped_chat = await chat(
        migrated_url, team.workspace, owner.id, team.operator, stop_requested_at="now()"
    )
    deleted_chat = await chat(
        migrated_url, team.workspace, owner.id, team.operator, deleted_at="now()"
    )
    resting = await chat(migrated_url, team.workspace, owner.id, team.operator, state="paused")
    others = [
        await ask(gateway, team.key, given)
        for given in (stopped_chat, deleted_chat, resting, None, uuid.uuid4())
    ]
    live = await chat(migrated_url, team.workspace, owner.id, team.operator)
    working = await ask(gateway, team.key, live)

    assert (frozen.status_code, error_code(frozen)) == (409, "workspace_frozen")
    assert (paused.status_code, error_code(paused)) == (409, "operator_paused")
    assert [(a.status_code, error_code(a)) for a in others] == [(403, "session_required")] * 5
    assert provider.calls == 1
    assert (await chat_row(migrated_url, frozen_chat))[:2] == ("paused", "workspace_frozen")
    assert (await chat_row(migrated_url, paused_chat))[:2] == ("paused", "operator_paused")
    assert (await chat_row(migrated_url, stopped_chat))[0] == "active"
    assert working.status_code == 200, working.text


async def test_a_platform_call_is_priced_and_metered_for_the_person_the_chat_and_the_agent(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)

    answer = await ask(gateway, team.key, session, agent="insights")

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["message"]["role"] == "assistant"
    assert body["message"]["content"] == "Done."
    assert body["usage"] == {"input_tokens": 100, "output_tokens": 50, "cost_usd": 0.0002}
    assert provider.calls == 1
    [row] = await usage_rows(migrated_url, team.workspace)
    assert row[:6] == (
        session,
        "insights",
        team.owner.id,
        uuid.UUID(team.operator),
        "platform",
        "agent",
    )
    assert row[6:] == (ACTUAL_COST, 100, 50, "ok")
    state = await chat_row(migrated_url, session)
    assert (state[2], state[3], state[4]) == (ACTUAL_COST, 100, 50)
    assert await redis_value(redis_endpoint, allowance_key(team.owner.id)) == "200"


async def test_two_concurrent_calls_at_the_last_cent_let_exactly_one_reach_the_provider(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    gateway: Running,
    provider: Provider,
) -> None:
    async def slowly(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1.5)
        return httpx.Response(200, json=ANSWER)

    provider.route.mock(side_effect=slowly)
    team = await crew(client, mailbox, migrated_url)
    first = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    second = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    estimate = priced_estimate(len(MESSAGES[0]["content"]), 4096, INPUT_PRICE, OUTPUT_PRICE)
    await set_redis(
        redis_endpoint,
        allowance_key(team.owner.id),
        int((Decimal("0.50") - estimate) * 1_000_000),
    )

    answers = await asyncio.gather(ask(gateway, team.key, first), ask(gateway, team.key, second))

    assert sorted(a.status_code for a in answers) == [200, 402]
    refused = next(a for a in answers if a.status_code == 402)
    assert error_code(refused) == "ai_allowance_spent"
    assert provider.calls == 1
    paused = [(await chat_row(migrated_url, session))[:2] for session in (first, second)]
    assert ("paused", "ai_allowance_spent") in paused


async def test_the_allowance_fails_closed_when_redis_is_down(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    settings = gateway_settings(migrated_url, redis_endpoint)
    settings.redis = settings.redis.model_copy(update={"port": 1, "host": "127.0.0.1"})

    with Running(mcp_app(settings)) as running:
        answer = await ask(running, team.key, session)

    assert (answer.status_code, error_code(answer)) == (503, "ai_allowance_unavailable")
    assert provider.calls == 0
    assert await usage_rows(migrated_url, team.workspace) == []
    assert (await chat_row(migrated_url, session))[0] == "active"


async def test_a_workspace_with_its_own_agent_assignment_is_not_charged_against_the_allowance(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    gateway: Running,
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    owned = await provider_in(client, team.owner.headers, team.workspace)
    await allowed(client, team.owner.headers, team.workspace, owned, migrated_url)
    monkeypatch.setattr(
        "src.app.infrastructure.ai.model_clients.chat_model", fake_chat_model({"ok": True})
    )
    spent_out = int(Decimal("0.50") * 1_000_000)
    await set_redis(redis_endpoint, allowance_key(team.owner.id), spent_out)

    answer = await ask(gateway, team.key, session, agent="playbooks")

    assert answer.status_code == 200, answer.text
    assert provider.calls == 0
    assert await redis_value(redis_endpoint, allowance_key(team.owner.id)) == str(spent_out)
    [row] = await usage_rows(migrated_url, team.workspace)
    assert (row[1], row[4], row[2], row[0]) == ("playbooks", "workspace", team.owner.id, session)


async def test_a_chat_over_its_allotment_pauses_and_a_new_message_grants_a_fresh_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    await sql(migrated_url, f"UPDATE assistant.sessions SET spent_usd = 1 WHERE id = '{session}'")

    over = await ask(gateway, team.key, session)
    state = await chat_row(migrated_url, session)
    asked = await client.post(
        f"/api/v1/assistant/sessions/{session}/messages",
        headers=team.owner.headers,
        json={"text": "carry on"},
    )
    again = await ask(gateway, team.key, session)

    assert (over.status_code, error_code(over)) == (409, "session_cap")
    assert state[:2] == ("paused", "session_cap")
    assert asked.status_code == 202, asked.text
    assert again.status_code == 200, again.text
    assert provider.calls == 1
    after = await sql(
        migrated_url,
        f"SELECT state, allotment_usd, spent_usd FROM assistant.sessions WHERE id = '{session}'",
    )
    assert after[0][0] == "active"
    assert after[0][1] == Decimal(1) + Decimal(1)
    assert after[0][2] == Decimal(1) + ACTUAL_COST


async def test_an_unknown_agent_and_oversized_or_malformed_bodies_never_reach_the_provider(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    unknown = await ask(gateway, team.key, session, agent="root")
    huge = await ask(
        gateway, team.key, session, messages=[{"role": "user", "content": "x" * 2_200_000}]
    )
    many_tools = await ask(
        gateway,
        team.key,
        session,
        tools=[
            {"type": "function", "function": {"name": f"t{n}", "parameters": {}}} for n in range(65)
        ],
    )
    wrong_choice = await ask(gateway, team.key, session, tool_choice="nothing")
    async with httpx.AsyncClient(timeout=20) as http:
        garbage = await http.post(
            f"http://127.0.0.1:{gateway.port}/assistant/model",
            content=b"{not json",
            headers={
                "Authorization": f"Bearer {team.key}",
                "X-Assistant-Session": str(session),
                "X-Assistant-Lease": str(session),
            },
        )

    assert [
        (a.status_code, error_code(a)) for a in (unknown, many_tools, wrong_choice, garbage)
    ] == [(422, "invalid_request")] * 4
    assert (huge.status_code, error_code(huge)) == (413, "request_too_large")
    assert provider.calls == 0
    assert (await chat_row(migrated_url, session))[0] == "active"


@pytest.mark.parametrize(
    "options", [{"fallback": False}, {"limit": "0"}], ids=["switch-off", "allowance-off"]
)
async def test_the_platform_route_for_the_assistant_follows_its_two_switches(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    provider: Provider,
    options: dict[str, Any],
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    other = await chat(migrated_url, team.workspace, team.owner.id, team.operator)

    with serving(migrated_url, redis_endpoint, **options) as off:
        refused = await ask(off, team.key, session)
    with serving(migrated_url, redis_endpoint) as on:
        working = await ask(on, team.key, other)

    assert (refused.status_code, error_code(refused)) == (503, "ai_unassigned")
    assert working.status_code == 200, working.text
    assert provider.calls == 1
    assert (await chat_row(migrated_url, session))[:2] == ("paused", "ai_unassigned")


async def test_the_assistant_status_shows_the_persons_allowance_only_on_the_platform_route(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    url = f"{WORKSPACES}/{team.workspace}/assistant"

    before = (await client.get(url, headers=team.owner.headers)).json()
    await ask(gateway, team.key, session)
    after = (await client.get(url, headers=team.owner.headers)).json()
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    owned = await provider_in(client, team.owner.headers, team.workspace)
    await allowed(client, team.owner.headers, team.workspace, owned, migrated_url)
    own = (await client.get(url, headers=team.owner.headers)).json()

    assert before["source"] == "platform"
    assert before["allowance"] == {"limit_usd": 0.5, "spent_usd": 0.0}
    assert after["allowance"] == {"limit_usd": 0.5, "spent_usd": 0.0002}
    assert (own["source"], own["allowance"]["limit_usd"]) == ("workspace", 0.5)


async def test_without_its_turns_lease_the_key_reaches_no_model(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)

    guessed = await ask(gateway, team.key, session, lease=uuid.uuid4())
    held = await ask(gateway, team.key, session)

    assert (guessed.status_code, error_code(guessed)) == (403, "session_required")
    assert held.status_code == 200, held.text
    assert provider.calls == 1


async def test_one_answer_asks_for_one_tool_call_and_a_deep_body_is_refused_not_crashed(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    tool = {"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}
    deep = "[" * 10_000 + "]" * 10_000
    nested: Any = {}
    for _ in range(100):
        nested = {"a": nested}

    answered = await ask(gateway, team.key, session, tools=[tool])
    sent = json.loads(provider.route.calls.last.request.content)
    async with httpx.AsyncClient(timeout=20) as http:
        crashed = await http.post(
            f"http://127.0.0.1:{gateway.port}/assistant/model",
            content=deep.encode(),
            headers={
                "Authorization": f"Bearer {team.key}",
                "X-Assistant-Session": str(session),
                "X-Assistant-Lease": str(session),
            },
        )
    too_deep = await ask(gateway, team.key, session, tool_choice="auto", extra=nested)

    assert answered.status_code == 200, answered.text
    assert sent["parallel_tool_calls"] is False
    assert (crashed.status_code, error_code(crashed)) == (400, "invalid_body")
    assert (too_deep.status_code, error_code(too_deep)) == (400, "invalid_body")
    assert provider.calls == 1


async def test_a_turn_whose_message_is_gone_pauses_without_calling_a_model(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    await sql(
        migrated_url,
        f"UPDATE assistant.wakeups SET message_seq = 7 WHERE session_id = '{session}'",
    )

    answer = await ask(gateway, team.key, session)

    assert (answer.status_code, error_code(answer)) == (409, "turn_message_missing")
    assert provider.calls == 0
    assert (await chat_row(migrated_url, session))[:2] == ("paused", "turn_message_missing")
