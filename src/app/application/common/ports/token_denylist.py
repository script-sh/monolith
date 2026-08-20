from abc import ABC, abstractmethod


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
