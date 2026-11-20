from __future__ import annotations

from typing import TYPE_CHECKING, Any

from langchain_core.callbacks import AsyncCallbackHandler

from src.app.application.ai.budget import cost_of_tokens
from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.meter import Balance, CallMeter, Flight
from src.app.infrastructure.ai.usage import TokenUsage, usage_of

if TYPE_CHECKING:
    import uuid
    from decimal import Decimal

    from langchain_core.messages import BaseMessage
    from langchain_core.outputs import LLMResult

    from src.app.application.common.ports.ai_allowance import AiAllowance
    from src.app.application.common.ports.ai_ledger import AiLedger, Reservation
    from src.app.application.common.ports.ai_models import Caller, Route

__all__ = ["Balance", "Flight", "LedgerCallback", "prompt_chars"]


def prompt_chars(messages: list[list[BaseMessage]]) -> int:
    return sum(
        len(message.content) if isinstance(message.content, str) else len(str(message.content))
        for batch in messages
        for message in batch
    )


class LedgerCallback(AsyncCallbackHandler):
    raise_error = True

    def __init__(
        self,
        ledger: AiLedger,
        route: Route,
        caller: Caller,
        balance: Balance | None,
        allowance: AiAllowance | None = None,
    ) -> None:
        self._route = route
        self._meter = CallMeter(ledger, route, caller, balance, allowance)
        self._flights: dict[uuid.UUID, Flight] = {}

    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: uuid.UUID,
        **_: Any,
    ) -> None:
        self._flights[run_id] = await self._meter.open(prompt_chars(messages), None)

    async def on_llm_end(self, response: LLMResult, *, run_id: uuid.UUID, **_: Any) -> None:
        flight = self._flights.pop(run_id, None)
        if flight is None:
            return
        usage = usage_of(response)
        cost, estimated = self._cost_of_answer(usage, flight.reservation)
        await self._meter.succeeded(flight, usage, cost, estimated, None)

    async def on_llm_error(self, error: BaseException, *, run_id: uuid.UUID, **_: Any) -> None:
        flight = self._flights.pop(run_id, None)
        if flight is None or not isinstance(error, Exception):
            return
        await self._meter.failed(flight, error)

    def _cost_of_answer(
        self, usage: TokenUsage, reservation: Reservation | None
    ) -> tuple[Decimal | None, bool]:
        route = self._route
        if usage.cost_usd is not None and route.kind is ProviderKind.OPENROUTER:
            return usage.cost_usd, False
        priced = cost_of_tokens(
            usage.input_tokens,
            usage.output_tokens,
            route.input_usd_per_mtok,
            route.output_usd_per_mtok,
        )
        if priced is not None:
            return priced, False
        if reservation is not None:
            return reservation.amount_usd, True
        return None, False
