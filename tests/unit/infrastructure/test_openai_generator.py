"""The LangChain step generator on the platform route against a mocked transport
(`GENERATION_SPEC.md`, `AI_PROVIDERS_SPEC.md` AP19)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from src.app.application.common.ports.ai_models import Caller
from src.app.application.common.ports.step_generator import (
    Finding,
    GenerationRequest,
    GeneratorUnavailableError,
    Turn,
)
from src.app.domain.steps.catalog import CATALOG
from src.app.infrastructure.ai.adapters import LangChainStepGenerator, StructuredAsker
from src.app.infrastructure.generation.prompt import answer_schema, system_prompt
from tests.ai_doubles import platform_clients, platform_route

BASE = "https://llm.test/v1"
KEY = "sk-test-do-not-leak-0123456789"
REQUEST = GenerationRequest(description="install nginx on port 8080", targets=("alpine",))


def asker() -> StructuredAsker:
    return StructuredAsker(platform_clients(BASE, KEY), platform_route(), Caller())


def adapter() -> LangChainStepGenerator:
    return LangChainStepGenerator(asker())


def completion(content: str | None, refusal: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-4o-mini",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content, "refusal": refusal},
            }
        ],
    }


@respx.mock
async def test_the_request_carries_model_schema_catalog_and_description() -> None:
    route = respx.post(f"{BASE}/chat/completions").respond(
        json=completion(json.dumps({"title": "Web", "notes": [], "steps": [], "refusal": None}))
    )

    await adapter().generate(REQUEST)

    sent = json.loads(route.calls.last.request.content)
    assert route.calls.last.request.headers["authorization"] == f"Bearer {KEY}"
    assert sent["model"] == "gpt-4o-mini"
    assert sent["response_format"]["json_schema"]["name"] == "playbook"
    assert sent["response_format"]["json_schema"]["schema"] == answer_schema()
    system, user = sent["messages"]
    assert all(f"- {info.name.value}:" in system["content"] for info in CATALOG)
    assert "Target OS: alpine" in user["content"]
    assert REQUEST.description in user["content"]


@respx.mock
async def test_feedback_and_the_previous_answer_go_back_to_the_model() -> None:
    route = respx.post(f"{BASE}/chat/completions").respond(
        json=completion(json.dumps({"title": "", "notes": [], "steps": [], "refusal": None}))
    )
    retry = GenerationRequest(
        description="x",
        targets=("ubuntu",),
        previous_steps=({"module": "teleport"},),
        feedback=(Finding("steps.0.payload", "Unknown module."),),
    )

    await adapter().generate(retry)

    user = json.loads(route.calls.last.request.content)["messages"][1]["content"]
    assert "steps.0.payload: Unknown module." in user
    assert '"teleport"' in user


@respx.mock
async def test_the_envelope_is_read_and_wrong_types_become_empty_fields() -> None:
    respx.post(f"{BASE}/chat/completions").respond(
        json=completion(
            json.dumps({"title": 7, "notes": ["kept", 3], "steps": {"no": "list"}, "refusal": ""})
        )
    )

    answer = await adapter().generate(REQUEST)

    assert (answer.title, answer.notes, answer.steps, answer.refusal) == ("", ("kept",), (), None)


@pytest.mark.parametrize(
    "body",
    [
        completion(None, refusal="I cannot help with that."),
        completion(json.dumps({"title": "", "notes": [], "steps": [], "refusal": "No."})),
    ],
)
@respx.mock
async def test_both_kinds_of_refusal_are_a_refusal(body: dict[str, Any]) -> None:
    respx.post(f"{BASE}/chat/completions").respond(json=body)

    answer = await adapter().generate(REQUEST)

    assert answer.refusal in {"I cannot help with that.", "No."}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json=completion("not json {")),
        httpx.Response(200, json=completion("[1, 2]")),
        httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {KEY}"}}),
        httpx.Response(500, json={"error": {"message": "boom"}}),
    ],
)
@respx.mock
async def test_provider_failures_are_unavailable_and_never_echo_the_key(
    response: httpx.Response,
) -> None:
    respx.post(f"{BASE}/chat/completions").mock(return_value=response)

    with pytest.raises(GeneratorUnavailableError) as failed:
        await adapter().generate(REQUEST)

    assert KEY not in str(failed.value)
    assert failed.value.__cause__ is None


@respx.mock
async def test_a_transport_failure_is_unavailable() -> None:
    respx.post(f"{BASE}/chat/completions").mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(GeneratorUnavailableError):
        await adapter().generate(REQUEST)


def test_the_answer_schema_resolves_every_reference_inside_itself() -> None:
    schema = answer_schema()
    text = json.dumps(schema)
    references = {part.split('"')[0] for part in text.split('"$ref": "#/$defs/')[1:]}

    assert references
    assert references <= set(schema["$defs"])
    assert "Modules:" in system_prompt()


@respx.mock
async def test_a_chat_sends_its_turns_between_the_rules_and_the_request() -> None:
    """REFINE_CHAT_SPEC C3: user text never lands above the rules, and the current request
    still comes last, with the draft in it."""
    route = respx.post(f"{BASE}/chat/completions").respond(
        json=completion(json.dumps({"title": "Web", "notes": [], "steps": [], "refusal": None}))
    )
    chat = GenerationRequest(
        description="now make that port 8443",
        targets=("alpine",),
        current_steps=({"module": "package", "name": "nginx", "state": "present"},),
        history=(
            Turn("user", "install nginx on port 8080"),
            Turn("assistant", "Installed nginx and opened 8080."),
        ),
    )

    await adapter().generate(chat)

    messages = json.loads(route.calls.last.request.content)["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "install nginx on port 8080"
    assert "now make that port 8443" in messages[3]["content"]
    assert '"nginx"' in messages[3]["content"]
