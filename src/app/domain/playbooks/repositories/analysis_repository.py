from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.analysis import VersionAnalysis
    from src.app.domain.playbooks.value_objects.identifiers import VersionId


class AnalysisRepository(ABC):
    @abstractmethod
    async def claim(self, version_id: VersionId, content_key: str) -> VersionAnalysis | None:
        """Creates the version's row as pending if it has none, then locks it for this transaction.
        None when another transaction holds the lock: somebody else is analysing it (V4)."""

    @abstractmethod
    async def save(self, analysis: VersionAnalysis) -> None: ...

    @abstractmethod
    async def get(self, version_id: VersionId) -> VersionAnalysis | None: ...

    @abstractmethod
    async def completed_with(self, content_key: str, analyzer: str) -> VersionAnalysis | None:
        """A finished analysis of the same content by the same analyzer, if any (V5)."""

    @abstractmethod
    async def due(self, *, since: datetime, limit: int) -> list[VersionId]:
        """Versions created since `since` with no analysis or a pending one (V3)."""
