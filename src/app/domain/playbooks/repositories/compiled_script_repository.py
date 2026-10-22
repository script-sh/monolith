from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.playbooks.entities.compiled_script import CompiledScript
    from src.app.domain.playbooks.value_objects.identifiers import VersionId


class CompiledScriptRepository(ABC):
    """No update method, on purpose. A stored script is written once; the absence of the
    operation is what enforces that, rather than a rule somebody has to remember."""

    @abstractmethod
    async def add(self, compiled: CompiledScript) -> None: ...

    @abstractmethod
    async def get(self, version_id: VersionId) -> CompiledScript | None: ...

    @abstractmethod
    async def exists_for(self, version_ids: list[VersionId]) -> set[VersionId]:
        """Which of these versions are servable, in one query - a listing must not ask per row."""
