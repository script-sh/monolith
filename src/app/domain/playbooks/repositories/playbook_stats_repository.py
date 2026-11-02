from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from datetime import date, datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId

RUN_STATUSES: Final = ("ok", "clean", "drift", "failed")
FINISHED: Final = frozenset({"ok", "clean"})


@dataclass(frozen=True, slots=True)
class DayStats:
    day: date
    fetches: int = 0
    identities: int = 0
    runs: dict[str, int] = field(default_factory=lambda: dict.fromkeys(RUN_STATUSES, 0))
    seconds_median: float | None = None
    seconds_p95: float | None = None


@dataclass(frozen=True, slots=True)
class PeriodTotals:
    fetches: int
    identities: int
    runs: int
    finished: int


class PlaybookStatsRepository(ABC):
    @abstractmethod
    async def daily(
        self, playbook_id: PlaybookId, start: datetime, end: datetime, zone: str
    ) -> list[DayStats]:
        """Days with any pull or run in [start, end), bucketed in `zone`; days without either
        are absent here and filled by the caller."""

    @abstractmethod
    async def totals(
        self, playbook_id: PlaybookId, start: datetime, end: datetime
    ) -> PeriodTotals: ...
