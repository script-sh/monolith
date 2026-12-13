from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx

from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeTarget
from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.probe import LangChainProviderProbe

PUBLIC = "198.51.100.7"
KEY = "sk-or-v1-0123456789abcdefSECRET"


def resolving(*addresses: str) -> Any:
    async def resolve(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolve


def probe(*addresses: str) -> LangChainProviderProbe:
    return LangChainProviderProbe(
        Transport(
            allow_private=False,
            resolver=resolving(*addresses or (PUBLIC,)),
            is_public=lambda address: address == PUBLIC,
        ),
        timeout_seconds=5,
    )


def target(kind: ProviderKind = ProviderKind.OPENROUTER) -> ProbeTarget:
    endpoint = {
        ProviderKind.OPENROUTER: "https://openrouter.ai/api/v1",
        ProviderKind.OPENAI_COMPATIBLE: "https://llm.example.com/v1",
    }[kind]
    return ProbeTarget(kind=kind, endpoint=endpoint, pinned=True, model="m", max_output_tokens=256)


def completion(content: str, **usage: Any) -> dict[str, Any]:
    return {
        "id": "c",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8, **usage},
    }


@respx.mock(assert_all_mocked=True)
async def test_a_pinned_call_goes_to_the_resolved_address_with_the_name_kept(
    respx_mock: respx.MockRouter,
) -> None:
    chat = respx_mock.post(f"https://{PUBLIC}/api/v1/chat/completions").respond(
        json=completion('{"reply": "pong"}', cost=0.00002)
    )
    respx_mock.get(f"https://{PUBLIC}/api/v1/key").respond(json={"data": {"limit_remaining": 4.5}})

    result = await probe().probe(target(), KEY)

    sent = chat.calls.last.request
    body = json.loads(sent.content)
    assert result.outcome is ProbeOutcome.OK
    assert (result.reply, result.cost_usd, result.balance_usd) == (
        "pong",
        Decimal("0.00002"),
        Decimal("4.5"),
    )
    assert sent.headers["host"] == "openrouter.ai"
    assert sent.extensions["sni_hostname"] == "openrouter.ai"
    assert body["usage"] == {"include": True}


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_a_name_with_one_private_address_is_never_called(
    respx_mock: respx.MockRouter,
) -> None:
    chat = respx_mock.post(f"https://{PUBLIC}/v1/chat/completions").respond(
        json=completion('{"reply": "pong"}')
    )

    result = await probe(PUBLIC, "10.0.0.5").probe(target(ProviderKind.OPENAI_COMPATIBLE), KEY)

    assert result.outcome is ProbeOutcome.PROVIDER_DOWN
    assert chat.call_count == 0


@pytest.mark.parametrize(
    ("status", "body", "outcome"),
    [
        (401, {"error": {"message": "bad key"}}, ProbeOutcome.INVALID_KEY),
        (402, {"error": {"message": "pay"}}, ProbeOutcome.INSUFFICIENT_FUNDS),
        (
            429,
            {"error": {"code": "insufficient_quota", "message": "quota"}},
            ProbeOutcome.INSUFFICIENT_FUNDS,
        ),
        (429, {"error": {"message": "slow down"}}, ProbeOutcome.RATE_LIMITED),
        (404, {"error": {"message": "no such model"}}, ProbeOutcome.MODEL_REJECTED),
        (503, {"error": {"message": "down"}}, ProbeOutcome.PROVIDER_DOWN),
    ],
)
@respx.mock(assert_all_mocked=True)
async def test_a_provider_failure_is_an_outcome_and_its_text_and_the_key_stay_out_of_the_log(
    respx_mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
    status: int,
    body: dict[str, Any],
    outcome: ProbeOutcome,
) -> None:
    respx_mock.post(f"https://{PUBLIC}/v1/chat/completions").respond(status, json=body)
    caplog.set_level(logging.DEBUG)

    result = await probe().probe(target(ProviderKind.OPENAI_COMPATIBLE), KEY)

    assert result.outcome is outcome
    assert result.reply is None
    assert KEY not in caplog.text
    assert KEY[-12:] not in caplog.text


@respx.mock(assert_all_mocked=True)
async def test_an_answer_that_is_not_the_schema_is_no_structured_output(
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.post(f"https://{PUBLIC}/v1/chat/completions").respond(
        json=completion("pong, I suppose")
    )

    result = await probe().probe(target(ProviderKind.OPENAI_COMPATIBLE), KEY)

    assert result.outcome is ProbeOutcome.NO_STRUCTURED_OUTPUT


@respx.mock(assert_all_mocked=True)
async def test_a_model_that_refuses_temperature_is_asked_again_without_it(
    respx_mock: respx.MockRouter,
) -> None:
    chat = respx_mock.post(f"https://{PUBLIC}/v1/chat/completions")
    chat.side_effect = [
        httpx.Response(
            400, json={"error": {"message": "Unsupported value: 'temperature' must be 1"}}
        ),
        httpx.Response(200, json=completion('{"reply": "pong"}')),
    ]

    result = await probe().probe(target(ProviderKind.OPENAI_COMPATIBLE), KEY)

    first, second = (json.loads(call.request.content) for call in chat.calls)
    assert result.outcome is ProbeOutcome.OK
    assert "temperature" in first
    assert "temperature" not in second


@respx.mock(assert_all_mocked=True)
async def test_an_empty_openrouter_balance_fails_a_passing_test(
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.post(f"https://{PUBLIC}/api/v1/chat/completions").respond(
        json=completion('{"reply": "pong"}')
    )
    respx_mock.get(f"https://{PUBLIC}/api/v1/key").respond(json={"data": {"limit_remaining": 0}})

    result = await probe().probe(target(), KEY)

    assert result.outcome is ProbeOutcome.INSUFFICIENT_FUNDS


def tool_call(cost: float) -> dict[str, Any]:
    answer = completion("", cost=cost)
    answer["choices"][0]["message"] = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "Echo", "arguments": '{"text": "pong"}'},
            }
        ],
    }
    answer["choices"][0]["finish_reason"] = "tool_calls"
    return answer


@respx.mock(assert_all_mocked=True)
async def test_effort_is_proven_across_a_replayed_tool_turn_and_both_calls_are_paid_for(
    respx_mock: respx.MockRouter,
) -> None:
    chat = respx_mock.post(f"https://{PUBLIC}/api/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(200, json=tool_call(0.001)),
            httpx.Response(200, json=completion("done", cost=0.002)),
        ]
    )

    result = await probe().probe_agent(target(), KEY, forced_tools=True, tools=False, effort=True)

    first, second = (json.loads(call.request.content) for call in chat.calls)
    assert result.outcome is ProbeOutcome.OK
    assert (result.cost_usd, result.input_tokens, result.output_tokens) == (
        Decimal("0.003"),
        10,
        6,
    )
    assert first["reasoning"] == second["reasoning"] == {"effort": "low"}
    assert (first["tool_choice"], "temperature" in first) == ("auto", False)
    assert [message["role"] for message in second["messages"]] == ["user", "assistant", "tool"]
    assert second["messages"][2]["tool_call_id"] == "call_1"


@pytest.mark.parametrize(
    "answers",
    [
        [httpx.Response(400, json={"error": {"message": "reasoning is not supported"}})],
        [httpx.Response(200, json=completion("pong"))],
        [
            httpx.Response(200, json=tool_call(0.001)),
            httpx.Response(400, json={"error": {"message": "thinking block required"}}),
        ],
    ],
)
@respx.mock(assert_all_mocked=True)
async def test_effort_that_is_refused_or_drops_the_tool_is_rejected(
    respx_mock: respx.MockRouter, answers: list[httpx.Response]
) -> None:
    respx_mock.post(f"https://{PUBLIC}/api/v1/chat/completions").mock(side_effect=answers)

    result = await probe().probe_agent(target(), KEY, forced_tools=True, tools=False, effort=True)

    assert result.outcome is ProbeOutcome.EFFORT_REJECTED
