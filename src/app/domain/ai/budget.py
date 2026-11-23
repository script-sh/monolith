from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderKind

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId

DEFAULT_PERSON_DAILY_USD: Final = Decimal("5.00")
MIN_BUDGET: Final = Decimal("0.01")
MAX_BUDGET: Final = Decimal("1000000")
MAX_PERSON_DAILY_USD: Final = MAX_BUDGET
MIN_USAGE_DAYS: Final = 1
MAX_USAGE_DAYS: Final = 90
DEFAULT_USAGE_DAYS: Final = 30
TEST_PURPOSE: Final = "test"
UNSETTLED: Final = "unsettled"


def has_cost_source(
    kind: ProviderKind,
    input_usd_per_mtok: Decimal | None,
    purpose: Purpose,
    usd_per_minute: Decimal | None,
) -> bool:
    if purpose is Purpose.TRANSCRIBE:
        return usd_per_minute is not None
    return kind is ProviderKind.OPENROUTER or input_usd_per_mtok is not None


@dataclass(frozen=True, slots=True)
class Budget:
    workspace_id: WorkspaceId
    monthly_usd: Decimal | None
    daily_usd: Decimal | None
    updated_by: UserId | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Spend:
    month_usd: Decimal
    today_usd: Decimal
    held_usd: Decimal


@dataclass(frozen=True, slots=True)
class UsageLine:
    purpose: str
    source: str
    provider_id: str | None
    provider_kind: str | None
    model: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    unknown_cost_calls: int
    audio_ms: int = 0

    @property
    def audio_seconds(self) -> int:
        return -(-self.audio_ms // 1000)


@dataclass(frozen=True, slots=True)
class PersonUsage:
    user_id: int
    username: str | None
    calls: int
    cost_usd: Decimal
    unknown_cost_calls: int


class BudgetRepository(ABC):
    @abstractmethod
    async def get(self, workspace_id: WorkspaceId) -> Budget | None: ...

    @abstractmethod
    async def upsert(self, budget: Budget) -> None: ...

    @abstractmethod
    async def remove(self, workspace_id: WorkspaceId) -> None: ...

    @abstractmethod
    async def spend(self, workspace_id: WorkspaceId) -> Spend: ...

    @abstractmethod
    async def assignment_without_cost_source(self, workspace_id: WorkspaceId) -> bool: ...

    @abstractmethod
    async def person_limit(self, workspace_id: WorkspaceId) -> Decimal: ...

    @abstractmethod
    async def set_person_limit(self, workspace_id: WorkspaceId, daily_usd: Decimal) -> None: ...


class UsageRepository(ABC):
    @abstractmethod
    async def report(self, workspace_id: WorkspaceId, days: int) -> list[UsageLine]: ...

    @abstractmethod
    async def people(self, workspace_id: WorkspaceId, days: int) -> list[PersonUsage]:
        """Spend on the workspace's own models per person who asked for it, highest first."""

    @abstractmethod
    async def convert_expired(self) -> int: ...

    @abstractmethod
    async def maintain(self) -> None: ...
