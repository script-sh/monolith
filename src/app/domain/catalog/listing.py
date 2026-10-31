"""Whether a playbook is in the public catalog (`CATALOG_SPEC.md` L1, L2)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from src.app.core.errors.base import NotFoundError, ValidationError

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.users.value_objects.user_id import UserId


class ListingRequiresPublicError(ValidationError):
    code = "listing_requires_public"

    def __init__(self) -> None:
        super().__init__("Only a public playbook can be listed in the catalog.")


class CatalogEntryNotFoundError(NotFoundError):
    code = "catalog_entry_not_found"

    def __init__(self) -> None:
        super().__init__("No such playbook in the catalog.")


class ListingRepository(ABC):
    @abstractmethod
    async def listed_at(self, playbook_id: PlaybookId) -> datetime | None: ...

    @abstractmethod
    async def list(self, playbook_id: PlaybookId, by: UserId, at: datetime) -> datetime:
        """Lists it, keeping the first `listed_at` if it already is; returns that time."""

    @abstractmethod
    async def unlist(self, playbook_id: PlaybookId) -> None: ...
