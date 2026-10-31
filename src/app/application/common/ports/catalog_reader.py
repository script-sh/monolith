from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID


class CatalogSort(StrEnum):
    POPULAR = "popular"
    RECENT = "recent"


@dataclass(frozen=True, slots=True)
class CatalogQuery:
    q: str | None = None
    tag: str | None = None
    os_target: str | None = None
    author: str | None = None
    sort: CatalogSort = CatalogSort.POPULAR
    limit: int = 20
    offset: int = 0


@dataclass(frozen=True, slots=True)
class CatalogItem:
    """`CATALOG_SPEC.md` L5. `author_kind` is the workspace kind; `author_name` a username or an
    organisation's name."""

    playbook_id: UUID
    title: str
    author_kind: str
    author_name: str
    tags: tuple[str, ...]
    targets: tuple[str, ...]
    version_id: UUID
    version_number: int
    step_count: int
    published_at: datetime
    pulls_30d: int
    forks: int


class CatalogReader(ABC):
    """Only what L3 lets a stranger read: listed, public, alive, and servable to anybody."""

    @abstractmethod
    async def search(self, query: CatalogQuery, now: datetime) -> tuple[list[CatalogItem], int]: ...

    @abstractmethod
    async def item(self, playbook_id: UUID, now: datetime) -> CatalogItem | None: ...
