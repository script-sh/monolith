"""The read model.

`tags` and `pulls` have no defaults on purpose. A default would let a call site that forgot to
look them up answer "no tags, never pulled" for a playbook that has both, with nothing failing;
required fields make that a type error instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime
    from uuid import UUID


@dataclass(frozen=True, slots=True)
class PullsDTO:
    count: int
    last_pulled_at: datetime | None

    @classmethod
    def never(cls) -> PullsDTO:
        return cls(count=0, last_pulled_at=None)


@dataclass(frozen=True, slots=True)
class StepDTO:
    index: int
    hash_id: str
    payload: Mapping[str, Any]
    context: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class VersionDTO:
    id: UUID
    short_id: str
    playbook_id: UUID
    version_number: int
    targets: tuple[str, ...]
    context: Mapping[str, Any]
    revoked_at: datetime | None
    restored_from_version_id: UUID | None
    created_at: datetime
    pullable: bool
    pulls: PullsDTO
    required_variables: tuple[str, ...]
    steps: tuple[StepDTO, ...]


@dataclass(frozen=True, slots=True)
class VersionSummaryDTO:
    id: UUID
    short_id: str
    version_number: int
    targets: tuple[str, ...]
    step_count: int
    revoked_at: datetime | None
    restored_from_version_id: UUID | None
    created_at: datetime
    pullable: bool
    pulls: PullsDTO


@dataclass(frozen=True, slots=True)
class PlaybookSummaryDTO:
    id: UUID
    short_id: str
    workspace_id: UUID
    title: str
    # Named `default_` because that is what it is: the value the next mint will start from,
    # not a property of the playbook. Each version freezes its own copy, so editing this
    # changes nothing about a link already handed out.
    default_targets: tuple[str, ...]
    visibility: str
    latest_link_enabled: bool
    tags: tuple[str, ...]
    # Over every version, revoked ones included: they were real runs.
    pulls: PullsDTO
    current_version: VersionSummaryDTO
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class PlaybookDetailDTO:
    summary: PlaybookSummaryDTO
    default_context: Mapping[str, Any]
    current_version: VersionDTO
    forked_from_version_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class PageDTO[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class PlaybookInsightDTO:
    tags: tuple[str, ...]
    pulls: PullsDTO

    @classmethod
    def fresh(cls) -> PlaybookInsightDTO:
        """For a playbook created in this very transaction, which nothing can have tagged or
        pulled yet."""
        return cls(tags=(), pulls=PullsDTO.never())


@dataclass(frozen=True, slots=True)
class ScriptDTO:
    script: str
    content_hash: str
    byte_size: int
    compiler_version: int
    gate_version: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TagCountDTO:
    tag: str
    count: int
