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
    version_number: int
    os_target: str
    step_count: int
    revoked_at: datetime | None
    created_at: datetime
    # Whether /pull would serve it. False for a version minted before the gate existed: it was
    # never checked, so it is never served, and the owner republishes. Without this the first
    # sign of that is a stranger's curl answering 409.
    pullable: bool


@dataclass(frozen=True, slots=True)
class PlaybookListing:
    id: UUID
    title: str
    default_os_target: str
    visibility: str
    latest_link_enabled: bool
    current_version: VersionListing
    created_at: datetime
    updated_at: datetime
