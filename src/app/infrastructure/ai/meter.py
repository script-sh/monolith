from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from src.app.application.ai.budget import priced_estimate
from src.app.application.ai.errors import AllowanceUnavailableError, InsufficientFundsError
from src.app.application.common.ports.ai_ledger import Reservation, UsageEntry
from src.app.application.common.ports.ai_models import RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure
from src.app.infrastructure.ai.errors import (
    answered_with_status,
    model_rejected,
    never_sent,
    reason_of,
)
from src.app.infrastructure.ai.usage import TokenUsage

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.app.application.common.ports.ai_allowance import AiAllowance, AllowanceHold
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import Caller, Route

logger = logging.getLogger(__name__)

OK: Final = "ok"
_ALLOWANCE_PURPOSES: Final = frozenset({Purpose.AGENT, Purpose.TRANSCRIBE})
UNPRICED_PERSON_HOLD: Final = Decimal("0.01")
type Balance = Callable[[], Awaitable[Decimal | None]]


@dataclass(frozen=True, slots=True)
class Flight:
    reservation: Reservation | None
    hold: AllowanceHold | None = None


class CallMeter:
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

    async def open(self, prompt_chars: int | None, amount_usd: Decimal | None) -> Flight:
        route = self._route
        reservation: Reservation | None = None
        hold: AllowanceHold | None = None
        if route.source is RouteSource.WORKSPACE:
            await self._refuse_when_unfunded()
            hold = await self._hold_person(prompt_chars, amount_usd)
            try:
                if prompt_chars is None:
                    reservation = await self._ledger.reserve_amount(route, self._caller, amount_usd)
                else:
                    reservation = await self._ledger.reserve(route, self._caller, prompt_chars)
            except BaseException:
                await self._safely(self._settle_allowance(Flight(None, hold), Decimal(0)))
                raise
        elif self._draws_on_allowance():
            hold = await self._hold_allowance(prompt_chars, amount_usd)
        return Flight(reservation, hold)

    async def _hold_person(
        self, prompt_chars: int | None, amount_usd: Decimal | None
    ) -> AllowanceHold | None:
        route = self._route
        limit = route.person_daily_usd
        user_id = self._caller.user_id
        if limit is None or limit <= 0 or user_id is None:
            return None
        if self._allowance is None:
            raise AllowanceUnavailableError
        estimate = amount_usd if prompt_chars is None else self._priced(prompt_chars)
        return await self._allowance.reserve_person(
            route.workspace_id.value, user_id, estimate or UNPRICED_PERSON_HOLD, limit
        )

    def _priced(self, prompt_chars: int) -> Decimal | None:
        route = self._route
        if route.input_usd_per_mtok is None or route.output_usd_per_mtok is None:
            return None
        return priced_estimate(
            prompt_chars,
            route.max_output_tokens,
            route.input_usd_per_mtok,
            route.output_usd_per_mtok,
        )

    def _draws_on_allowance(self) -> bool:
        route = self._route
        return route.purpose in _ALLOWANCE_PURPOSES and not route.offline

    async def _hold_allowance(
        self, prompt_chars: int | None, amount_usd: Decimal | None
    ) -> AllowanceHold:
        route = self._route
        user_id = self._caller.user_id
        if self._allowance is None or user_id is None:
            raise AllowanceUnavailableError
        if prompt_chars is None:
            if amount_usd is None:
                raise AllowanceUnavailableError
            return await self._allowance.reserve(user_id, amount_usd)
        if route.input_usd_per_mtok is None or route.output_usd_per_mtok is None:
            raise AllowanceUnavailableError
        estimate = priced_estimate(
            prompt_chars,
            route.max_output_tokens,
            route.input_usd_per_mtok,
            route.output_usd_per_mtok,
        )
        return await self._allowance.reserve(user_id, estimate)

    async def succeeded(
        self,
        flight: Flight,
        usage: TokenUsage,
        cost: Decimal | None,
        estimated: bool,
        audio_ms: int | None = None,
    ) -> None:
        await self._safely(self._settle_allowance(flight, cost))
        await self._safely(self._write(flight, usage, cost, estimated, OK, audio_ms))
        await self._safely(self._touch_provider(succeeded=True, failure=None))

    async def failed(self, flight: Flight, error: Exception) -> None:
        cost, estimated = self._cost_of_failure(error, flight.reservation)
        reason = reason_of(error)
        spent = None if flight.hold is None else self._spent_on_failure(error, flight.hold)
        await self._safely(self._settle_allowance(flight, spent))
        await self._safely(self._write(flight, TokenUsage(), cost, estimated, reason.value, None))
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
        self,
        flight: Flight,
        usage: TokenUsage,
        cost: Decimal | None,
        estimated: bool,
        outcome: str,
        audio_ms: int | None,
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
            audio_ms=audio_ms,
            input_usd_per_mtok=route.input_usd_per_mtok,
            output_usd_per_mtok=route.output_usd_per_mtok,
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
