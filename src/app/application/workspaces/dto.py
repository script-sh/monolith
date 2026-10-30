from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True, slots=True)
class WorkspaceDTO:
    id: str
    kind: str
    name: str
    role: str
    member_count: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MemberDTO:
    user_id: int
    username: str | None
    # Only for a caller who may manage members: a viewer sees who is there, not how to mail them.
    email: str | None
    role: str
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class InvitationDTO:
    id: int
    email: str
    role: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class InvitationPreviewDTO:
    workspace_name: str
    role: str
    invited_by: str | None
    email: str
    expires_at: datetime
