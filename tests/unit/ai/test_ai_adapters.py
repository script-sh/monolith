from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import httpx2
import pytest
import respx

from src.app.application.ai.providers import AiProvidersDisabledError
from src.app.application.common.ports.ai_models import Caller, ProviderError, Route, RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import (
    Provider,
    ProviderFailure,
    ProviderKind,
    ProviderScope,
    ProviderStatus,
    sealing_context,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.ai.adapters import (
    LangChainStepGenerator,
    ModelAdapters,
    StructuredAsker,
)
from src.app.infrastructure.ai.balance import OpenRouterBalance
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.model_clients import ModelClients, PlatformEndpoint
from src.app.infrastructure.security.aes_secret_box import AesSecretBox
from tests.ai_doubles import WORKSPACE, RecordingLedger, platform_clients, platform_route
from tests.unit.application.fakes import FakeCache
from tests.unit.infrastructure.test_openai_generator import completion

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from langchain_core.language_models import BaseChatModel

    from src.app.application.common.ports.step_generator import GenerationRequest

KEY = "sk-live-0123456789abcdefSECRET"
BASE = "https://llm.test/v1"
PUBLIC = "198.51.100.7"
REQUEST_DESCRIPTION = "install nginx"
BOX = AesSecretBox.from_hex("ab" * 32)
OTHER_BOX = AesSecretBox.from_hex("cd" * 32)
ENVELOPE = json.dumps({"title": "Web", "notes": [], "steps": [], "refusal": None})


def request() -> GenerationRequest:
    from src.app.application.common.ports.step_generator import GenerationRequest

    return GenerationRequest(description=REQUEST_DESCRIPTION, targets=("ubuntu",))


def provider(kind: ProviderKind, box: AesSecretBox = BOX, base_url: str | None = None) -> Provider:
    identity = uuid.uuid4()
    return Provider(
        id=identity,
        scope=ProviderScope.of_workspace(WORKSPACE),
        kind=kind,
        name="Mine",
        base_url=base_url,
        key_sealed=box.seal(KEY.encode(), sealing_context(identity)),
        key_hint="CRET",
        status=ProviderStatus.OK,
        last_error=None,
        last_error_at=None,
        last_used_at=None,
        last_tested_at=None,
        disabled_at=None,
        created_by=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def workspace_route(found: Provider, model: str = "m") -> Route:
    return Route(
        source=RouteSource.WORKSPACE,
        workspace_id=WORKSPACE,
        purpose=Purpose.GENERATE,
        kind=found.kind,
        model=model,
        max_output_tokens=512,
        identity=f"{found.kind.value}:{model}@{found.id}",
        provider_id=found.id,
    )


def clients_for(found: Provider, transport: Transport | None = None) -> ModelClients:
    async def lookup(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> Provider | None:
        return found if provider_id == found.id else None

    return ModelClients(
        lookup,
        BOX,
        transport or Transport(allow_private=False),
        None,
        RecordingLedger(),
        OpenRouterBalance(FakeCache(), Transport(allow_private=False)),
        timeout_seconds=5,
    )


def generator(clients: ModelClients, route: Route) -> LangChainStepGenerator:
    return LangChainStepGenerator(StructuredAsker(clients, route, Caller(user_id=1)))


class Exploding(ModelClients):
    def __init__(self, failure: BaseException) -> None:
        super().__init__(
            platform_clients(BASE, KEY)._lookup,
            BOX,
            Transport(False),
            None,
            RecordingLedger(),
            OpenRouterBalance(FakeCache(), Transport(False)),
            timeout_seconds=1,
        )
        self._failure = failure

    @asynccontextmanager
    async def for_(
        self, route: Route, caller: Caller, **options: Any
    ) -> AsyncIterator[BaseChatModel]:
        raise self._failure
        yield


async def test_an_unmapped_failure_becomes_a_provider_error_that_carries_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    exploding = Exploding(ValueError(f"connection string with {KEY}"))

    with pytest.raises(ProviderError) as failed:
        await generator(exploding, platform_route()).generate(request())

    assert failed.value.reason is ProviderFailure.PROVIDER_DOWN
    assert KEY not in str(failed.value)
    assert failed.value.__cause__ is None
    assert failed.value.__suppress_context__
    assert KEY not in caplog.text


async def test_our_own_refusals_pass_through_and_a_cancellation_is_not_swallowed() -> None:
    refusal = AiProvidersDisabledError()

    with pytest.raises(AiProvidersDisabledError) as refused:
        await generator(Exploding(refusal), platform_route()).generate(request())
    with pytest.raises(asyncio.CancelledError):
        await generator(Exploding(asyncio.CancelledError()), platform_route()).generate(request())

    assert refused.value is refusal


async def test_a_key_sealed_under_another_key_disables_providers_and_names_only_the_row(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    found = provider(ProviderKind.OPENROUTER, box=OTHER_BOX)

    with pytest.raises(AiProvidersDisabledError):
        await generator(clients_for(found), workspace_route(found)).generate(request())

    assert str(found.id) in "".join(str(vars(record)) for record in caplog.records)
    assert KEY not in caplog.text


@respx.mock(assert_all_mocked=True)
async def test_a_model_that_rejects_temperature_is_retried_once_and_stays_without_it(
    respx_mock: respx.MockRouter,
) -> None:
    rejected = httpx.Response(
        400, json={"error": {"message": "Unsupported value: 'temperature' does not support 0.2"}}
    )
    chat = respx_mock.post(f"{BASE}/chat/completions").mock(
        side_effect=[
            rejected,
            httpx.Response(200, json=completion(ENVELOPE)),
            httpx.Response(200, json=completion(ENVELOPE)),
        ]
    )
    asker = StructuredAsker(platform_clients(BASE, KEY), platform_route(), Caller())
    adapter = LangChainStepGenerator(asker)

    await adapter.generate(request())
    await adapter.generate(request())

    sent = [json.loads(call.request.content) for call in chat.calls]
    assert [body.get("temperature") for body in sent] == [0.2, None, None]


def tool_call(document: dict[str, Any]) -> dict[str, Any]:
    answer = completion("")
    answer["choices"][0]["message"] = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "playbook", "arguments": json.dumps(document)},
            }
        ],
    }
    return answer


@respx.mock(assert_all_mocked=True)
async def test_a_schema_the_provider_cannot_compile_is_asked_again_as_a_forced_tool_and_stays_one(
    respx_mock: respx.MockRouter,
) -> None:
    refused = httpx.Response(400, json={"error": {"message": "The compiled grammar is too large"}})
    answered = httpx.Response(200, json=tool_call({"title": "Web", "notes": [], "steps": []}))
    chat = respx_mock.post(f"{BASE}/chat/completions").mock(
        side_effect=[refused, answered, answered]
    )
    asker = StructuredAsker(platform_clients(BASE, KEY), platform_route(), Caller())
    adapter = LangChainStepGenerator(asker)

    first = await adapter.generate(request())
    await adapter.generate(request())

    sent = [json.loads(call.request.content) for call in chat.calls]
    assert first.title == "Web"
    assert ["response_format" in body for body in sent] == [True, False, False]
    assert ["tools" in body for body in sent] == [False, True, True]


@respx.mock(assert_all_mocked=True)
async def test_a_bad_request_about_money_is_not_retried_as_a_tool(
    respx_mock: respx.MockRouter,
) -> None:
    chat = respx_mock.post(f"{BASE}/chat/completions").respond(
        400, json={"error": {"message": "Your credit balance is too low"}}
    )
    adapter = LangChainStepGenerator(
        StructuredAsker(platform_clients(BASE, KEY), platform_route(), Caller())
    )

    with pytest.raises(ProviderError) as refused:
        await adapter.generate(request())

    assert refused.value.reason is ProviderFailure.INSUFFICIENT_FUNDS
    assert chat.call_count == 1


@respx.mock(assert_all_mocked=True)
async def test_a_workspace_route_is_pinned_and_the_platform_route_is_not(
    respx_mock: respx.MockRouter,
) -> None:
    chat = respx_mock.post("http://10.0.0.5/v1/chat/completions").respond(json=completion(ENVELOPE))
    private = Transport(
        allow_private=False, resolver=_resolving("10.0.0.5"), is_public=lambda _: False
    )
    found = provider(ProviderKind.OPENAI_COMPATIBLE, base_url="https://llm.example.com/v1")

    with pytest.raises(ProviderError):
        await generator(clients_for(found, private), workspace_route(found)).generate(request())
    on_workspace = chat.call_count
    platform = ModelClients(
        _no_provider,
        BOX,
        private,
        PlatformEndpoint("http://10.0.0.5/v1", KEY),
        RecordingLedger(),
        OpenRouterBalance(FakeCache(), private),
        timeout_seconds=5,
    )
    answer = await generator(platform, platform_route()).generate(request())

    assert (on_workspace, chat.call_count) == (0, 1)
    assert answer.title == "Web"


async def test_anthropic_answers_through_a_forced_tool_call_with_the_unsealed_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx2.Request] = []

    async def answer(self: httpx2.AsyncHTTPTransport, request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-x",
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 3, "output_tokens": 4},
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "playbook",
                        "input": {"title": "Web", "notes": ["n"], "steps": [], "refusal": None},
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", answer)
    found = provider(ProviderKind.ANTHROPIC)

    reply = await generator(clients_for(found), workspace_route(found, "claude-x")).generate(
        request()
    )

    (sent,) = seen
    body = json.loads(sent.content)
    assert (sent.url.host, sent.headers["authorization"]) == ("api.anthropic.com", f"Bearer {KEY}")
    assert body["tool_choice"]["name"] == "playbook"
    assert body["tools"][0]["name"] == "playbook"
    assert (reply.title, reply.notes) == ("Web", ("n",))


def test_offline_routes_get_the_offline_adapters_and_others_carry_the_route_identity() -> None:
    adapters = ModelAdapters(platform_clients(BASE, KEY))
    offline = Route(
        RouteSource.PLATFORM, WorkspaceId(uuid.uuid4()), Purpose.EXPLAIN, None, "fake", 4096, "fake"
    )
    real = platform_route(Purpose.ANALYZE, "gpt-4o-mini")

    assert adapters.explainer(offline, Caller()).identity == "fake"
    assert adapters.analyzer(offline, Caller()).identity == "offline-rules-v1"
    assert adapters.analyzer(real, Caller()).identity == "openai:gpt-4o-mini"


async def _no_provider(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> None:
    return None


def _resolving(*addresses: str) -> Any:
    async def resolve(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolve
