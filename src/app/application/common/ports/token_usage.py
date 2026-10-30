from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


class TokenUsage(ABC):
    """Stamps `last_used_at` on a token that opened a pull, in a transaction of its own (T8)."""

    @abstractmethod
    async def touch(self, token_hash: str, at: datetime) -> None: ...
