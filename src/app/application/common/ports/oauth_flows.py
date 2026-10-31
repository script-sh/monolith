from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.users.identities.identity import Provider


class OAuthFlowUnavailableError(Exception):
    pass


class OAuthIntent(StrEnum):
    SIGN_IN = "sign_in"
    LINK = "link"


@dataclass(frozen=True, slots=True)
class OAuthFlow:
    """What a started sign-in remembers until the browser comes back (O4). `user_id` is the
    account a link was started from; None for a sign-in."""

    provider: Provider
    intent: OAuthIntent
    code_verifier: str
    user_id: int | None


class OAuthFlows(ABC):
    @abstractmethod
    async def begin(self, flow: OAuthFlow, ttl_seconds: int) -> str:
        """Stores the flow under a fresh state and returns that state."""

    @abstractmethod
    async def take(self, state: str) -> OAuthFlow | None:
        """The flow, removed; None if unknown, expired or already taken."""
