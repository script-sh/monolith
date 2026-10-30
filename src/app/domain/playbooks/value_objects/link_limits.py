"""How long a version's link lives and how often it serves (`POLICIES_SPEC.md` P8, P9)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from src.app.core.errors.base import ValidationError

if TYPE_CHECKING:
    from datetime import datetime

MAX_PULLS_LIMIT: Final = 1_000_000


class LimitsLoosenedError(ValidationError):
    """A limit only ever tightens: somebody may already rely on a link dying."""

    code = "limits_loosened"


@dataclass(frozen=True, slots=True)
class LinkLimits:
    expires_at: datetime | None = None
    max_pulls: int | None = None
    pulls_used: int = 0

    @property
    def counted(self) -> bool:
        return self.max_pulls is not None

    def expired(self, now: datetime) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def tightened(
        self, *, expires_at: datetime | None, max_pulls: int | None, now: datetime
    ) -> LinkLimits:
        """None leaves a limit as it is; a value may only be earlier or lower than the current
        one, and an expiry must lie in the future."""
        if expires_at is not None:
            if expires_at <= now:
                raise LimitsLoosenedError("An expiry must be in the future.")
            if self.expires_at is not None and expires_at > self.expires_at:
                raise LimitsLoosenedError("An expiry can only be moved earlier.")
        if max_pulls is not None:
            if not 1 <= max_pulls <= MAX_PULLS_LIMIT:
                raise LimitsLoosenedError(f"A pull limit is 1 to {MAX_PULLS_LIMIT}.")
            if self.max_pulls is not None and max_pulls > self.max_pulls:
                raise LimitsLoosenedError("A pull limit can only be lowered.")
        return LinkLimits(
            expires_at=self.expires_at if expires_at is None else expires_at,
            max_pulls=self.max_pulls if max_pulls is None else max_pulls,
            pulls_used=self.pulls_used,
        )
