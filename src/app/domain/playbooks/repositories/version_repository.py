from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.projections import VersionListing
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.playbooks.value_objects.short_id import ShortId


class VersionRepository(ABC):
    @abstractmethod
    async def add(self, version: PlaybookVersion) -> None: ...

    @abstractmethod
    async def get_current(self, playbook_id: PlaybookId) -> PlaybookVersion | None: ...

    @abstractmethod
    async def get_with_playbook(
        self, version_id: VersionId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        """One query. The playbook is needed for the ownership check, and fetching it in a
        second round trip is a race as well as a cost."""

    @abstractmethod
    async def for_pull(self, version_id: VersionId) -> tuple[PlaybookVersion, Playbook] | None:
        """Like `get_with_playbook` but **without** the soft-delete filter.

        Deleting a playbook revokes every one of its versions, and `/pull` is documented to
        answer 410 for a revoked version. Filtering deleted playbooks out first would make that
        410 unreachable for the commonest cause of revocation and answer 404 instead - the
        owner would be told the link never existed rather than that they killed it.
        """

    @abstractmethod
    async def current_for_pull(
        self, playbook_id: PlaybookId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        """The same, resolved through a playbook's current version, for the opt-in latest link."""

    @abstractmethod
    async def for_pull_by_short(self, short_id: ShortId) -> tuple[PlaybookVersion, Playbook] | None:
        """`for_pull` by the version's short id."""

    @abstractmethod
    async def current_for_pull_by_short(
        self, short_id: ShortId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        """`current_for_pull` by the playbook's short id."""

    @abstractmethod
    async def next_version_number(self, playbook_id: PlaybookId) -> int:
        """max+1, which is only correct while the caller holds the playbook row lock. The
        unique constraint on (playbook_id, version_number) is the backstop if a future path
        forgets the lock - reaching it means this code is wrong, not that a caller misbehaved,
        so it deliberately has no user-facing error code."""

    @abstractmethod
    async def list_for_playbook(
        self, playbook_id: PlaybookId, limit: int, offset: int
    ) -> tuple[list[VersionListing], int]: ...
