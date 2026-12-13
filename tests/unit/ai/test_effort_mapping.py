from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest

from src.app.application.common.ports.ai_models import Route, RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.catalog import EffortStyle
from src.app.domain.ai.chat_models import Effort
from src.app.domain.ai.providers import ProviderKind
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.ai.adapters import FORCED_TOOL, NATIVE_FORMAT, _method_for
from src.app.infrastructure.ai.clients import ModelSpec, Transport, chat_model
from src.app.infrastructure.ai.model_clients import extra_body, spec_effort


def route(kind: ProviderKind | None, *, effort: bool, forced_tools: bool = True) -> Route:
    return Route(
        source=RouteSource.WORKSPACE,
        workspace_id=WorkspaceId(uuid.uuid4()),
        purpose=Purpose.AGENT,
        kind=kind,
        model="m",
        max_output_tokens=1024,
        identity="x",
        input_usd_per_mtok=Decimal(1),
        output_usd_per_mtok=Decimal(2),
        effort=Effort.HIGH if effort else None,
        effort_style=EffortStyle.REASONING if effort else None,
        forced_tools=forced_tools,
    )


def spec(kind: ProviderKind, effort: str | None) -> ModelSpec:
    return ModelSpec(
        kind=kind,
        endpoint="https://api.example.com/v1",
        key="k",
        model="m",
        max_output_tokens=1024,
        timeout_seconds=5,
        pinned=False,
        temperature=0.2,
        effort=effort,
    )


@pytest.mark.parametrize(
    ("kind", "body", "on_spec"),
    [
        (ProviderKind.OPENROUTER, {"reasoning": {"effort": "high"}}, None),
        (ProviderKind.OPENAI, None, "high"),
        (ProviderKind.ANTHROPIC, None, "high"),
        (None, None, "high"),
    ],
)
def test_effort_goes_to_exactly_one_place_per_kind(
    kind: ProviderKind | None, body: dict[str, object] | None, on_spec: str | None
) -> None:
    chosen = route(kind, effort=True)
    plain = route(kind, effort=False)

    sent = extra_body(chosen)

    assert spec_effort(chosen) == on_spec
    assert spec_effort(plain) is None
    if kind is ProviderKind.OPENROUTER:
        assert sent == {"usage": {"include": True}, **(body or {})}
        assert extra_body(plain) == {"usage": {"include": True}}
    else:
        assert sent is None


def payload_of(model: Any) -> dict[str, Any]:
    return dict(model._get_request_payload([("human", "hi")]))


async def test_an_effort_is_never_sent_with_a_temperature() -> None:
    transport = Transport(allow_private=True)
    async with chat_model(spec(ProviderKind.ANTHROPIC, "low"), transport) as claude:
        claude_payload = payload_of(claude)
    async with chat_model(spec(ProviderKind.OPENAI, "low"), transport) as openai:
        openai_payload = payload_of(openai)
    async with chat_model(
        spec(ProviderKind.OPENAI, None), transport, extra_body={"reasoning": {"effort": "low"}}
    ) as routed:
        routed_payload = payload_of(routed)

    assert claude_payload["output_config"] == {"effort": "low"}
    assert openai_payload["reasoning_effort"] == "low"
    assert "temperature" not in claude_payload
    assert "temperature" not in openai_payload
    assert "temperature" not in routed_payload


@pytest.mark.parametrize(("forced_tools", "method"), [(True, FORCED_TOOL), (False, NATIVE_FORMAT)])
def test_claude_that_refuses_a_forced_tool_answers_through_its_own_format(
    forced_tools: bool, method: str
) -> None:
    chosen = route(ProviderKind.ANTHROPIC, effort=False, forced_tools=forced_tools)

    assert _method_for(chosen) == method
