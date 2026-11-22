"""Per-version facts the workspace policy reads: link limits, releases, and the payloads it
judges (`POLICIES_SPEC.md`)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.playbooks.value_objects.link_limits import LinkLimits
    from src.app.domain.users.value_objects.user_id import UserId


@dataclass(frozen=True, slots=True)
class Release:
    released_by: str | None
    released_at: datetime


class VersionPolicyRepository(ABC):
    @abstractmethod
    async def limits(self, version_id: VersionId) -> LinkLimits:
        """No row is no limit."""

    @abstractmethod
    async def save_limits(self, version_id: VersionId, limits: LinkLimits) -> None:
        """Writes the limits and leaves `pulls_used` as it is."""

    @abstractmethod
    async def release(self, version_id: VersionId) -> Release | None: ...

    @abstractmethod
    async def add_release(self, version_id: VersionId, by: UserId, at: datetime) -> None: ...

    @abstractmethod
    async def remove_release(self, version_id: VersionId) -> bool: ...

    @abstractmethod
    async def remove_releases_of(self, playbook_id: PlaybookId) -> None:
        """Every version of the playbook: a release is one workspace's decision."""

    @abstractmethod
    async def payloads(self, version_id: VersionId) -> list[tuple[int, dict[str, Any]]]:
        """(step index, payload document), one query over the assembly and the CAS."""
