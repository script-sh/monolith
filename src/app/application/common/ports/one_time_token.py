from abc import ABC, abstractmethod
from enum import StrEnum


class TokenPurpose(StrEnum):
    """Namespaces a token, so one issued to verify an address cannot be redeemed to reset
    the password on it."""

    EMAIL_VERIFICATION = "verify"
    PASSWORD_RESET = "reset"
    ACCOUNT_REACTIVATION = "react"
    CONSOLE_HANDOFF = "handoff"


class OneTimeTokenUnavailableError(Exception):
    pass


class OneTimeTokens(ABC):
    @abstractmethod
    async def issue(self, purpose: TokenPurpose, subject: str, ttl_seconds: int) -> str:
        """Returns the token to mail. Only a hash of it is stored, so a dump of the store
        yields nothing usable."""

    @abstractmethod
    async def consume(self, purpose: TokenPurpose, token: str) -> str | None:
        """Returns the subject and invalidates the token in one atomic step, so the same
        link cannot be redeemed twice. None if unknown, expired or already used."""
