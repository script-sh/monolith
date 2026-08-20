from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.token_jti import TokenJti
    from src.app.domain.users.value_objects.user_id import UserId


class TokenType(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"


@dataclass(frozen=True, slots=True)
class IssuedAccessToken:
    token: str
    expires_in: int


@dataclass(frozen=True, slots=True)
class IssuedRefreshToken:
    token: str
    jti: TokenJti
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class AccessTokenClaims:
    user_id: UserId
    jti: TokenJti
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class RefreshTokenClaims:
    user_id: UserId
    jti: TokenJti


class TokenService(ABC):
    @abstractmethod
    def issue_access(self, user_id: UserId) -> IssuedAccessToken: ...

    @abstractmethod
    def issue_refresh(self, user_id: UserId) -> IssuedRefreshToken: ...

    @abstractmethod
    def decode_access(self, token: str) -> AccessTokenClaims:
        """Rejects a refresh token presented here, and vice versa."""

    @abstractmethod
    def decode_refresh(self, token: str) -> RefreshTokenClaims: ...
