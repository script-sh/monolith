from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


class TokenUsage(ABC):
    """Stamps `last_used_at` on a token that opened a pull, in a transaction of its own (T8).
    `machine` picks the table: a personal token and a machine token never share a hash."""

    @abstractmethod
    async def touch(self, token_hash: str, at: datetime, *, machine: bool = False) -> None: ...
