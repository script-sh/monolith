from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.playbooks.projections import Overview
    from src.app.domain.workspaces.value_objects import WorkspaceId


class OverviewRepository(ABC):
    @abstractmethod
    async def for_workspace(self, workspace_id: WorkspaceId, *, top: int) -> Overview:
        """A handful of aggregate queries, none of them per playbook. `top` bounds both lists."""
