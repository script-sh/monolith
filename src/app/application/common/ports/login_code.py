from abc import ABC, abstractmethod


class LoginCodeUnavailableError(Exception):
    """Raised by adapters instead of a driver error, so a sign-in refuses rather than guesses
    when the store is down."""


class LoginCodes(ABC):
    @abstractmethod
    async def issue(self, subject: str, ttl_seconds: int) -> str:
        """Returns a fresh code for `subject`, replacing any pending one. The replacement keeps
        the tries already spent on the one it replaces, so asking again is not a way to get
        more guesses. Only a keyed hash is stored: the code is too short for a plain hash to
        protect it."""

    @abstractmethod
    async def redeem(
        self,
        subject: str,
        code: str,
        max_attempts: int,
        *,
        max_failures: int,
        failure_window_seconds: int,
    ) -> bool:
        """True exactly once per issued code. Wrong guesses are also counted per subject across
        codes, for `failure_window_seconds` from the first; once `max_failures` is reached
        nothing redeems until the window ends, whatever is typed - issuing a fresh code is not a
        way round it. Counting the attempt, comparing and consuming are
        one atomic step, so two concurrent correct submissions cannot both succeed. A wrong
        guess that exhausts `max_attempts` destroys the code, and a correct guess on the last
        allowed attempt still succeeds."""
