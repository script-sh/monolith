from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True, slots=True)
class WebhookResult:
    """`status` is the receiver's HTTP status, None when no response came; `error` explains a
    refusal or a transport failure."""

    status: int | None
    error: str | None = None

    @property
    def delivered(self) -> bool:
        return self.status is not None and 200 <= self.status < 300


class WebhookSender(ABC):
    @abstractmethod
    async def post(self, url: str, body: bytes, headers: Mapping[str, str]) -> WebhookResult:
        """Never raises: every failure is a result the delivery log can show."""
