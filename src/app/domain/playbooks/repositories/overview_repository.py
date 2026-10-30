from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.playbooks.projections import Overview
    from src.app.domain.users.value_objects.user_id import UserId


class OverviewRepository(ABC):
    @abstractmethod
    async def for_owner(self, user_id: UserId, *, top: int) -> Overview:
        """A handful of aggregate queries, none of them per playbook. `top` bounds both lists."""
