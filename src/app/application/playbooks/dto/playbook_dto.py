"""The read model. No DTO here carries `visibility`: the column exists, but nothing outside
the purge job may observe it until the pull endpoint gives it meaning."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime
    from uuid import UUID


@dataclass(frozen=True, slots=True)
class StepDTO:
    index: int
    hash_id: str
    payload: Mapping[str, Any]
    context: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class VersionDTO:
    id: UUID
    playbook_id: UUID
    version_number: int
    os_target: str
    context: Mapping[str, Any]
    revoked_at: datetime | None
    created_at: datetime
    pullable: bool
    steps: tuple[StepDTO, ...]


@dataclass(frozen=True, slots=True)
class VersionSummaryDTO:
    id: UUID
    version_number: int
    os_target: str
    step_count: int
    revoked_at: datetime | None
    created_at: datetime
    pullable: bool


@dataclass(frozen=True, slots=True)
class PlaybookSummaryDTO:
    id: UUID
    title: str
    # Named `default_` because that is what it is: the value the next mint will start from,
    # not a property of the playbook. Each version freezes its own copy, so editing this
    # changes nothing about a link already handed out.
    default_os_target: str
    visibility: str
    latest_link_enabled: bool
    current_version: VersionSummaryDTO
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class PlaybookDetailDTO:
    summary: PlaybookSummaryDTO
    default_context: Mapping[str, Any]
    current_version: VersionDTO


@dataclass(frozen=True, slots=True)
class PageDTO[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int
