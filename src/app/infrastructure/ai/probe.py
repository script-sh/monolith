from __future__ import annotations

import time
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Final

from langchain_core.exceptions import OutputParserException
from pydantic import BaseModel, ValidationError

from src.app.application.common.ports.ai_models import (
    ProbeOutcome,
    ProbeResult,
    ProviderProbe,
)
from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.clients import ModelSpec, chat_model
from src.app.infrastructure.ai.errors import Failure, classify, mentions_temperature

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_models import ProbeTarget
    from src.app.infrastructure.ai.clients import Transport

MAX_REPLY: Final = 200
PROMPT: Final = "Answer with reply = pong."
_OUTCOME_OF: Final = {
    Failure.INSUFFICIENT_FUNDS: ProbeOutcome.INSUFFICIENT_FUNDS,
    Failure.INVALID_KEY: ProbeOutcome.INVALID_KEY,
    Failure.RATE_LIMITED: ProbeOutcome.RATE_LIMITED,
    Failure.PROVIDER_DOWN: ProbeOutcome.PROVIDER_DOWN,
    Failure.MODEL_REJECTED: ProbeOutcome.MODEL_REJECTED,
}


class Pong(BaseModel):
    reply: str


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def openrouter_cost(raw: Any) -> Decimal | None:
    metadata = getattr(raw, "response_metadata", None) or {}
    usage = metadata.get("token_usage") or {}
    return _decimal(usage.get("cost")) if isinstance(usage, dict) else None


class LangChainProviderProbe(ProviderProbe):
    def __init__(self, transport: Transport, *, timeout_seconds: float) -> None:
        self._transport = transport
        self._timeout_seconds = timeout_seconds

    async def probe(self, target: ProbeTarget, key: str) -> ProbeResult:
        spec = ModelSpec(
            kind=target.kind,
            endpoint=target.endpoint,
            key=key,
            model=target.model,
            max_output_tokens=target.max_output_tokens,
            timeout_seconds=self._timeout_seconds,
            pinned=target.pinned and target.kind is not ProviderKind.ANTHROPIC,
            max_retries=0,
        )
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
        balance = await self._balance(spec) if target.kind is ProviderKind.OPENROUTER else None
        if not isinstance(parsed, Pong):
            return ProbeResult(ProbeOutcome.NO_STRUCTURED_OUTPUT, latency, None, cost, balance)
        outcome = (
            ProbeOutcome.INSUFFICIENT_FUNDS
            if balance is not None and balance <= 0
            else ProbeOutcome.OK
        )
        return ProbeResult(outcome, latency, parsed.reply[:MAX_REPLY], cost, balance)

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
        try:
            async with self._transport.client(spec) as client:
                response = await client.get(
                    f"{spec.endpoint}/key", headers={"Authorization": f"Bearer {spec.key}"}
                )
            if response.status_code != 200:
                return None
            data = response.json().get("data") or {}
            return _decimal(data.get("limit_remaining")) if isinstance(data, dict) else None
        except Exception:
            return None

    @staticmethod
    def _since(started: float) -> int:
        return int((time.monotonic() - started) * 1000)
