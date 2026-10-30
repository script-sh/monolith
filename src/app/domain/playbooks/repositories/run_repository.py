from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.run_report import RecordedRun, RunReport

RUNS_KEPT_PER_VERSION: Final = 100


class RunRepository(ABC):
    @abstractmethod
    async def add(self, report: RunReport) -> None:
        """Stores the report and drops the version's oldest beyond `RUNS_KEPT_PER_VERSION`."""

    @abstractmethod
    async def for_playbook(self, playbook_id: PlaybookId, limit: int) -> list[RecordedRun]:
        """Newest first, across every version of the playbook."""
