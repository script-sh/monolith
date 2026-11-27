"""Read projections the repositories return for listings.

They exist so a listing is one query. Loading whole aggregates to render a page would mean a
query per row for the step count, and the listing never needs the steps themselves.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID


@dataclass(frozen=True, slots=True)
class VersionListing:
    id: UUID
    short_id: str
    version_number: int
    targets: tuple[str, ...]
    step_count: int
    revoked_at: datetime | None
    created_at: datetime
    restored_from_version_id: UUID | None
    # Whether /pull would serve it. False for a version minted before the gate existed: it was
    # never checked, so it is never served, and the owner republishes. Without this the first
    # sign of that is a stranger's curl answering 409.
    pullable: bool


@dataclass(frozen=True, slots=True)
class PlaybookListing:
    id: UUID
    short_id: str
    workspace_id: UUID
    title: str
    default_targets: tuple[str, ...]
    visibility: str
    latest_link_enabled: bool
    current_version: VersionListing
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class PullStats:
    """How often /pull served a version, and when it last did. Counts only: no address and no
    user agent is kept, so this is not an audit log and must not grow into one quietly."""

    count: int
    last_pulled_at: datetime | None


@dataclass(frozen=True, slots=True)
class TagCount:
    tag: str
    count: int


@dataclass(frozen=True, slots=True)
class PlaybookPulls:
    id: UUID
    title: str
    count: int


@dataclass(frozen=True, slots=True)
class RecentPlaybook:
    id: UUID
    title: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Overview:
    """One owner's account at a glance. Deleted playbooks are not counted anywhere."""

    playbooks: int
    private: int
    versions: int
    tags: int
    pulls: PullStats
    most_pulled: tuple[PlaybookPulls, ...]
    recently_updated: tuple[RecentPlaybook, ...]
