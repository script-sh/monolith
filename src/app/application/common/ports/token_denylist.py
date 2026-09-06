from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


class TokenDenylistUnavailableError(Exception):
    """Raised by adapters instead of a driver error, so the caller decides what losing the
    denylist means."""


class TokenDenylist(ABC):
    """Revocation for access tokens, which are otherwise valid until they expire."""

    @abstractmethod
    async def block(self, jti: str, ttl_seconds: int) -> None:
        """Entries expire with the token itself: once it can no longer be presented, there
        is nothing left to deny."""

    @abstractmethod
    async def is_blocked(self, jti: str) -> bool: ...

    @abstractmethod
    async def block_issued_before(self, subject: str, cutoff: datetime, ttl_seconds: int) -> None:
        """Invalidates every access token issued to a subject before the cutoff.

        Needed where the token to revoke is not the one being presented - a password reset
        arrives unauthenticated, so the only handle on an attacker's live token is its age.
        """

    @abstractmethod
    async def cutoff_for(self, subject: str) -> datetime | None: ...
