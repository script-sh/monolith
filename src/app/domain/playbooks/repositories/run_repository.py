from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.origin import Origin
    from src.app.domain.playbooks.value_objects.run_report import RecordedRun, RunReport

RUNS_KEPT_PER_VERSION: Final = 100


class RunRepository(ABC):
    @abstractmethod
    async def add(self, report: RunReport, origin: Origin) -> None:
        """Stores the report under `origin` - whose address replaces the report's own, since it
        may be truncated (`MACHINES_SPEC.md` M13) - and drops the version's oldest beyond
        `RUNS_KEPT_PER_VERSION`."""

    @abstractmethod
    async def for_playbook(self, playbook_id: PlaybookId, limit: int) -> list[RecordedRun]:
        """Newest first, across every version of the playbook."""
