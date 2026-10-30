from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.projections import PullStats
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId


class PullStatsRepository(ABC):
    """The read side. Writing goes through the `PullCounter` port, in a transaction of its own."""

    @abstractmethod
    async def for_versions(self, ids: Sequence[VersionId]) -> dict[VersionId, PullStats]:
        """One query; a version never pulled is absent."""

    @abstractmethod
    async def for_playbooks(self, ids: Sequence[PlaybookId]) -> dict[PlaybookId, PullStats]:
        """Summed over every version, revoked ones included - they were real runs."""
