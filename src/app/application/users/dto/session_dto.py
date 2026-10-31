from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True, slots=True)
class SessionDTO:
    """Carries the refresh token as data; the presentation layer decides it becomes a cookie."""

    access_token: str
    expires_in: int
    refresh_token: str
    refresh_expires_at: datetime


@dataclass(frozen=True, slots=True)
class MfaChallengeDTO:
    """The first factor passed and a second is owed (`MFA_SPEC.md` M4). No session yet."""

    mfa_token: str
    expires_in: int
