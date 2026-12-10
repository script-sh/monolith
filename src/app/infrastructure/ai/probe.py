from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, ToolMessage, convert_to_messages
from langchain_core.messages.utils import convert_to_openai_messages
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

    from langchain_core.messages import BaseMessage

    from src.app.application.common.ports.ai_models import ProbeTarget
    from src.app.infrastructure.ai.clients import Transport

MAX_REPLY: Final = 200
PROMPT: Final = "Answer with reply = pong."
TOOL_PROMPT: Final = "Call the Echo tool with text = pong. Do not answer in prose."
EFFORT_PROBED: Final = "low"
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


def _extra(kind: ProviderKind, *, reasoning: bool = False) -> dict[str, Any] | None:
    if kind is not ProviderKind.OPENROUTER:
        return None
    extra: dict[str, Any] = {"usage": {"include": True}}
    if reasoning:
        extra["reasoning"] = {"effort": EFFORT_PROBED}
    return extra


def _echoed(message: Any) -> dict[str, Any] | None:
    calls = getattr(message, "tool_calls", None) or []
    return next((call for call in calls if call.get("name") == Echo.__name__), None)


class _Spent:
    def __init__(self, kind: ProviderKind) -> None:
        self._kind = kind
        self._cost: Decimal | None = None
        self._input = 0
        self._output = 0
        self._counted = False
        self.reply: str | None = None

    def add(self, message: Any) -> None:
        tokens = getattr(message, "usage_metadata", None) or {}
        self._input += count_of(tokens.get("input_tokens")) or 0
        self._output += count_of(tokens.get("output_tokens")) or 0
        self._counted = True
        if self._kind is ProviderKind.OPENROUTER:
            cost = openrouter_cost(message)
            if cost is not None:
                self._cost = cost if self._cost is None else self._cost + cost
        echoed = _echoed(message)
        if echoed is not None and self.reply is None:
            self.reply = str(echoed.get("args", {}).get("text", ""))[:MAX_REPLY]

    def result(
        self, outcome: ProbeOutcome, latency_ms: int, *, reply: str | None = None
    ) -> ProbeResult:
        return ProbeResult(
            outcome,
            latency_ms,
            reply,
            self._cost,
            None,
            self._input if self._counted else None,
            self._output if self._counted else None,
        )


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
        self,
        target: ProbeTarget,
        key: str,
        *,
        forced_tools: bool,
        tools: bool = True,
        effort: bool = False,
    ) -> ProbeResult:
        spec = self._spec(target, key)
        started = time.monotonic()
        spent = _Spent(target.kind)
        try:
            if tools:
                message = await self._tolerant(spec, forced_tools)
                spent.add(message)
                if _echoed(message) is None:
                    return spent.result(ProbeOutcome.NO_TOOL_CALLS, self._since(started))
            if effort:
                outcome = await self._effort(spec, spent)
                if outcome is not ProbeOutcome.OK:
                    return spent.result(outcome, self._since(started))
        except Exception as failure:
            return spent.result(_OUTCOME_OF[classify(failure)[0]], self._since(started))
        return spent.result(ProbeOutcome.OK, self._since(started), reply=spent.reply)

    async def _tolerant(self, spec: ModelSpec, forced_tools: bool) -> Any:
        try:
            return await self._call_tool(spec, forced_tools=forced_tools)
        except Exception as failure:
            if not mentions_temperature(failure):
                raise
            return await self._call_tool(replace(spec, temperature=None), forced_tools=forced_tools)

    async def _effort(self, spec: ModelSpec, spent: _Spent) -> ProbeOutcome:
        reasoning = spec.kind is ProviderKind.OPENROUTER
        effort_spec = replace(spec, temperature=None, effort=None if reasoning else EFFORT_PROBED)
        extra = _extra(spec.kind, reasoning=reasoning)
        asked: list[BaseMessage] = [HumanMessage(content=TOOL_PROMPT)]
        try:
            async with chat_model(effort_spec, self._transport, extra_body=extra) as model:
                bound = model.bind_tools([Echo], tool_choice="auto")
                first = await bound.ainvoke(asked)
                spent.add(first)
                call = _echoed(first)
                if call is None:
                    return ProbeOutcome.EFFORT_REJECTED
                replayed = convert_to_messages(convert_to_openai_messages([*asked, first]))
                result = ToolMessage(content="pong", tool_call_id=str(call.get("id") or ""))
                spent.add(await bound.ainvoke([*replayed, result]))
        except Exception as failure:
            if classify(failure)[0] is Failure.MODEL_REJECTED:
                return ProbeOutcome.EFFORT_REJECTED
            raise
        return ProbeOutcome.OK

    async def _call_tool(self, spec: ModelSpec, *, forced_tools: bool) -> Any:
        choice = "auto"
        if forced_tools:
            choice = "any" if spec.kind is ProviderKind.ANTHROPIC else "required"
        async with chat_model(spec, self._transport, extra_body=_extra(spec.kind)) as model:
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
