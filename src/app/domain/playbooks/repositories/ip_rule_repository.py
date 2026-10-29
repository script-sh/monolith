from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.ip_rule import IpRule


class IpRuleRepository(ABC):
    @abstractmethod
    async def for_playbook(self, playbook_id: PlaybookId) -> list[IpRule]:
        """Oldest first. Read on every pull, uncached: access policy is live."""

    @abstractmethod
    async def add(self, rule: IpRule) -> IpRule:
        """Raises `IpRuleExistsError` for a duplicate `(mode, network)` on the same playbook."""

    @abstractmethod
    async def remove(self, playbook_id: PlaybookId, rule_id: int) -> bool:
        """False when no rule with that id belongs to that playbook - including one that belongs
        to another, so a rule cannot be deleted through somebody else's playbook."""
