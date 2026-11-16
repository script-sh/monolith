from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

from langchain_core.callbacks import AsyncCallbackHandler

from src.app.application.ai.budget import cost_of_tokens, priced_estimate
from src.app.application.ai.errors import AllowanceUnavailableError, InsufficientFundsError
from src.app.application.common.ports.ai_ledger import Reservation, UsageEntry
from src.app.application.common.ports.ai_models import RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.infrastructure.ai.errors import (
    answered_with_status,
    model_rejected,
    never_sent,
    reason_of,
)
from src.app.infrastructure.ai.usage import TokenUsage, usage_of

if TYPE_CHECKING:
    import uuid
    from collections.abc import Awaitable, Callable

    from langchain_core.messages import BaseMessage
    from langchain_core.outputs import LLMResult

    from src.app.application.common.ports.ai_allowance import AiAllowance, AllowanceHold
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import Caller, Route

logger = logging.getLogger(__name__)

OK: Final = "ok"
type Balance = Callable[[], Awaitable[Decimal | None]]


@dataclass(frozen=True, slots=True)
class Flight:
    reservation: Reservation | None
    hold: AllowanceHold | None = None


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
        self._ledger = ledger
        self._allowance = allowance
        self._route = route
        self._caller = caller
        self._balance = balance
        self._flights: dict[uuid.UUID, Flight] = {}

    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: uuid.UUID,
        **_: Any,
    ) -> None:
        route = self._route
        reservation: Reservation | None = None
        hold: AllowanceHold | None = None
        if route.source is RouteSource.WORKSPACE:
            await self._refuse_when_unfunded()
            reservation = await self._ledger.reserve(route, self._caller, prompt_chars(messages))
        elif self._draws_on_allowance():
            hold = await self._hold_allowance(prompt_chars(messages))
        self._flights[run_id] = Flight(reservation, hold)

    def _draws_on_allowance(self) -> bool:
        route = self._route
        return route.purpose is Purpose.AGENT and not route.offline

    async def _hold_allowance(self, chars: int) -> AllowanceHold:
        route = self._route
        user_id = self._caller.user_id
        if (
            self._allowance is None
            or user_id is None
            or route.input_usd_per_mtok is None
            or route.output_usd_per_mtok is None
        ):
            raise AllowanceUnavailableError
        estimate = priced_estimate(
            chars, route.max_output_tokens, route.input_usd_per_mtok, route.output_usd_per_mtok
        )
        return await self._allowance.reserve(user_id, estimate)

    async def on_llm_end(self, response: LLMResult, *, run_id: uuid.UUID, **_: Any) -> None:
        flight = self._flights.pop(run_id, None)
        if flight is None:
            return
        usage = usage_of(response)
        cost, estimated = self._cost_of_answer(usage, flight.reservation)
        await self._safely(self._settle_allowance(flight, cost))
        await self._safely(self._write(flight, usage, cost, estimated, OK))
        await self._safely(self._touch_provider(succeeded=True, failure=None))

    async def on_llm_error(self, error: BaseException, *, run_id: uuid.UUID, **_: Any) -> None:
        flight = self._flights.pop(run_id, None)
        if flight is None or not isinstance(error, Exception):
            return
        cost, estimated = self._cost_of_failure(error, flight.reservation)
        reason = reason_of(error)
        spent = None if flight.hold is None else self._spent_on_failure(error, flight.hold)
        await self._safely(self._settle_allowance(flight, spent))
        await self._safely(self._write(flight, TokenUsage(), cost, estimated, reason.value))
        if not model_rejected(error):
            await self._safely(self._touch_provider(succeeded=False, failure=reason))

    @staticmethod
    async def _safely(work: Awaitable[None]) -> None:
        try:
            await work
        except Exception as failure:
            logger.warning("ai_settle_failed", extra={"reason": type(failure).__name__})

    @staticmethod
    def _spent_on_failure(error: Exception, hold: AllowanceHold) -> Decimal:
        if never_sent(error) or answered_with_status(error):
            return Decimal(0)
        return hold.estimate_usd

    async def _settle_allowance(self, flight: Flight, actual: Decimal | None) -> None:
        if flight.hold is None or self._allowance is None:
            return
        await self._allowance.settle(
            flight.hold, flight.hold.estimate_usd if actual is None else actual
        )

    async def _refuse_when_unfunded(self) -> None:
        route = self._route
        if self._balance is None or route.provider_id is None:
            return
        remaining = await self._balance()
        if remaining is None or remaining > 0:
            return
        try:
            await self._ledger.provider_failed(
                route.provider_id, ProviderFailure.INSUFFICIENT_FUNDS
            )
        except Exception as failure:
            logger.warning("ai_status_not_kept", extra={"reason": type(failure).__name__})
        raise InsufficientFundsError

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

    @staticmethod
    def _cost_of_failure(
        error: Exception, reservation: Reservation | None
    ) -> tuple[Decimal | None, bool]:
        if reservation is None:
            return None, False
        if never_sent(error) or answered_with_status(error):
            return Decimal(0), False
        return reservation.amount_usd, True

    async def _write(
        self, flight: Flight, usage: TokenUsage, cost: Decimal | None, estimated: bool, outcome: str
    ) -> None:
        route = self._route
        entry = UsageEntry(
            workspace_id=route.workspace_id,
            purpose=route.purpose.value,
            source=route.source.value,
            provider_id=route.provider_id,
            provider_kind=None if route.kind is None else route.kind.value,
            model=route.model,
            user_id=self._caller.user_id,
            operator_id=self._caller.operator_id,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost,
            cost_estimated=estimated,
            outcome=outcome,
            session_id=self._caller.session_id,
            agent=self._caller.agent,
        )
        reservation = flight.reservation
        await self._ledger.settle(entry, None if reservation is None else reservation.id)

    async def _touch_provider(self, *, succeeded: bool, failure: ProviderFailure | None) -> None:
        provider_id = self._route.provider_id
        if provider_id is None:
            return
        if succeeded:
            await self._ledger.provider_succeeded(provider_id)
        elif failure is not None:
            await self._ledger.provider_failed(provider_id, failure)
