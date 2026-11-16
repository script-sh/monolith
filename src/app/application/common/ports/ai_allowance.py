from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from decimal import Decimal


@dataclass(frozen=True, slots=True)
class AllowanceHold:
    day: str
    user_id: int
    estimate_usd: Decimal


class AiAllowance(ABC):
    @abstractmethod
    async def reserve(self, user_id: int, estimate_usd: Decimal) -> AllowanceHold:
        """Holds the estimate against today's allowance in one atomic step. Raises
        `AllowanceSpentError` when it does not fit and `AllowanceUnavailableError` when the
        store cannot answer: an unmeasurable allowance is not an allowance."""

    @abstractmethod
    async def settle(self, hold: AllowanceHold, actual_usd: Decimal) -> None:
        """Replaces the hold by what the call really cost, on the day the hold was made."""

    @abstractmethod
    async def spent(self, user_id: int) -> Decimal | None:
        """Today's spend, or None when the store cannot say."""

    @property
    @abstractmethod
    def limit_usd(self) -> Decimal: ...
