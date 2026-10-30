from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.projections import TagCount
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.workspaces.value_objects import WorkspaceId


class TagRepository(ABC):
    @abstractmethod
    async def for_playbooks(self, ids: Sequence[PlaybookId]) -> dict[PlaybookId, tuple[str, ...]]:
        """Alphabetical per playbook, in one query; a playbook with no tags is absent."""

    @abstractmethod
    async def replace(self, playbook_id: PlaybookId, tags: Sequence[str]) -> None:
        """The whole set, already normalised. Only correct under the playbook row lock: two
        replacements interleaving their delete and insert would collide on the primary key."""

    @abstractmethod
    async def counts_in(self, workspace_id: WorkspaceId) -> list[TagCount]:
        """Alphabetical, counting only playbooks that are not deleted."""
