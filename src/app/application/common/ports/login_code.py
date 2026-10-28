from abc import ABC, abstractmethod


class LoginCodeUnavailableError(Exception):
    """Raised by adapters instead of a driver error, so a sign-in refuses rather than guesses
    when the store is down."""


class LoginCodes(ABC):
    @abstractmethod
    async def issue(self, subject: str, ttl_seconds: int) -> str:
        """Returns a fresh code for `subject`, replacing any pending one and resetting its
        attempt budget. Only a keyed hash is stored: the code is too short for a plain hash to
        protect it."""

    @abstractmethod
    async def redeem(self, subject: str, code: str, max_attempts: int) -> bool:
        """True exactly once per issued code. Counting the attempt, comparing and consuming are
        one atomic step, so two concurrent correct submissions cannot both succeed. A wrong
        guess that exhausts `max_attempts` destroys the code, and a correct guess on the last
        allowed attempt still succeeds."""
