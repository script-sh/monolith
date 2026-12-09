from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final

from langchain_core.exceptions import OutputParserException
from pydantic import BaseModel, ValidationError

from src.app.application.common.ports.ai_models import (
    ProbeOutcome,
    ProbeResult,
    ProviderProbe,
)
from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.balance import fetch_limit_remaining
from src.app.infrastructure.ai.clients import ModelSpec, chat_model
from src.app.infrastructure.ai.errors import Failure, classify, mentions_temperature
from src.app.infrastructure.ai.usage import cost_in, count_of

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import ProbeTarget
    from src.app.infrastructure.ai.clients import Transport

MAX_REPLY: Final = 200
PROMPT: Final = "Answer with reply = pong."
TOOL_PROMPT: Final = "Call the Echo tool with text = pong. Do not answer in prose."
_OUTCOME_OF: Final = {
    Failure.INSUFFICIENT_FUNDS: ProbeOutcome.INSUFFICIENT_FUNDS,
    Failure.INVALID_KEY: ProbeOutcome.INVALID_KEY,
    Failure.RATE_LIMITED: ProbeOutcome.RATE_LIMITED,
    Failure.PROVIDER_DOWN: ProbeOutcome.PROVIDER_DOWN,
    Failure.MODEL_REJECTED: ProbeOutcome.MODEL_REJECTED,
}


class Pong(BaseModel):
    reply: str


class Echo(BaseModel):
    """Echo a word back."""

    text: str


def openrouter_cost(raw: Any) -> Decimal | None:
    return cost_in(getattr(raw, "response_metadata", None))


class LangChainProviderProbe(ProviderProbe):
    def __init__(self, transport: Transport, *, timeout_seconds: float) -> None:
        self._transport = transport
        self._timeout_seconds = timeout_seconds

    def _spec(self, target: ProbeTarget, key: str) -> ModelSpec:
        return ModelSpec(
            kind=target.kind,
            endpoint=target.endpoint,
            key=key,
            model=target.model,
            max_output_tokens=target.max_output_tokens,
            timeout_seconds=self._timeout_seconds,
            pinned=target.pinned and target.kind is not ProviderKind.ANTHROPIC,
            max_retries=0,
        )

    async def probe_agent(
        self, target: ProbeTarget, key: str, *, forced_tools: bool
    ) -> ProbeResult:
        spec = self._spec(target, key)
        started = time.monotonic()
        try:
            try:
                message = await self._call_tool(spec, forced_tools=forced_tools)
            except Exception as failure:
                if not mentions_temperature(failure):
                    raise
                message = await self._call_tool(
                    replace(spec, temperature=None), forced_tools=forced_tools
                )
        except Exception as failure:
            outcome = _OUTCOME_OF[classify(failure)[0]]
            return ProbeResult(outcome, self._since(started), None, None, None)
        latency = self._since(started)
        cost = openrouter_cost(message) if target.kind is ProviderKind.OPENROUTER else None
        tokens = getattr(message, "usage_metadata", None) or {}
        calls = getattr(message, "tool_calls", None) or []
        echoed = next((call for call in calls if call.get("name") == Echo.__name__), None)
        if echoed is None:
            outcome = ProbeOutcome.NO_TOOL_CALLS
            reply = None
        else:
            outcome = ProbeOutcome.OK
            reply = str(echoed.get("args", {}).get("text", ""))[:MAX_REPLY]
        return ProbeResult(
            outcome,
            latency,
            reply,
            cost,
            None,
            count_of(tokens.get("input_tokens")),
            count_of(tokens.get("output_tokens")),
        )

    async def _call_tool(self, spec: ModelSpec, *, forced_tools: bool) -> Any:
        extra = {"usage": {"include": True}} if spec.kind is ProviderKind.OPENROUTER else None
        choice = "auto"
        if forced_tools:
            choice = "any" if spec.kind is ProviderKind.ANTHROPIC else "required"
        async with chat_model(spec, self._transport, extra_body=extra) as model:
            return await model.bind_tools([Echo], tool_choice=choice).ainvoke(TOOL_PROMPT)

    async def probe(self, target: ProbeTarget, key: str) -> ProbeResult:
        spec = self._spec(target, key)
        started = time.monotonic()
        try:
            try:
                answer = await self._ask(spec)
            except Exception as failure:
                if not mentions_temperature(failure):
                    raise
                answer = await self._ask(replace(spec, temperature=None))
        except ValidationError, OutputParserException:
            return ProbeResult(
                ProbeOutcome.NO_STRUCTURED_OUTPUT, self._since(started), None, None, None
            )
        except Exception as failure:
            outcome = _OUTCOME_OF[classify(failure)[0]]
            return ProbeResult(outcome, self._since(started), None, None, None)

        latency = self._since(started)
        parsed = answer.get("parsed")
        raw = answer.get("raw")
        cost = openrouter_cost(raw) if target.kind is ProviderKind.OPENROUTER else None
        tokens = getattr(raw, "usage_metadata", None) or {}
        input_tokens = count_of(tokens.get("input_tokens"))
        output_tokens = count_of(tokens.get("output_tokens"))
        balance = await self._balance(spec) if target.kind is ProviderKind.OPENROUTER else None
        if not isinstance(parsed, Pong):
            return ProbeResult(
                ProbeOutcome.NO_STRUCTURED_OUTPUT,
                latency,
                None,
                cost,
                balance,
                input_tokens,
                output_tokens,
            )
        outcome = (
            ProbeOutcome.INSUFFICIENT_FUNDS
            if balance is not None and balance <= 0
            else ProbeOutcome.OK
        )
        return ProbeResult(
            outcome,
            latency,
            parsed.reply[:MAX_REPLY],
            cost,
            balance,
            input_tokens,
            output_tokens,
        )

    async def _ask(self, spec: ModelSpec) -> dict[str, Any]:
        extra = {"usage": {"include": True}} if spec.kind is ProviderKind.OPENROUTER else None
        async with chat_model(spec, self._transport, extra_body=extra) as model:
            if spec.kind is ProviderKind.ANTHROPIC:
                structured = model.with_structured_output(
                    Pong, method="function_calling", include_raw=True
                )
            else:
                structured = model.with_structured_output(
                    Pong, method="json_schema", strict=False, include_raw=True
                )
            answer = await structured.ainvoke(PROMPT)
        return answer if isinstance(answer, dict) else {"parsed": answer, "raw": None}

    async def _balance(self, spec: ModelSpec) -> Decimal | None:
        return await fetch_limit_remaining(self._transport, spec)

    @staticmethod
    def _since(started: float) -> int:
        return int((time.monotonic() - started) * 1000)
