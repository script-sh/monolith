from __future__ import annotations

from abc import ABC, abstractmethod


class MfaChallengeUnavailableError(Exception):
    pass


class MfaChallenges(ABC):
    """The pending second step of a sign-in (`MFA_SPEC.md` M4): a high-entropy token that names
    the user whose first factor passed, for a few minutes and a few wrong codes."""

    @abstractmethod
    async def issue(self, subject: str, ttl_seconds: int) -> str: ...

    @abstractmethod
    async def subject(self, token: str) -> str | None:
        """Who the challenge is for; None if unknown, expired, spent or worn out."""

    @abstractmethod
    async def fail(self, token: str, limit: int) -> None:
        """Counts a wrong code; the `limit`-th one deletes the challenge."""

    @abstractmethod
    async def spend(self, token: str) -> bool:
        """Deletes it. True for exactly one caller, so two right codes racing make one session."""
