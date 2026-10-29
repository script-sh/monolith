from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from src.app.domain.users.value_objects.password import (
    MAX_PASSWORD_BYTES,
    MIN_PASSWORD_BYTES,
)
from src.app.presentation.api.v1.schemas.user_schemas import UserResponse


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class RefreshRequest(BaseModel):
    """Body fallback for clients without a cookie jar; browsers send the cookie instead."""

    refresh_token: str | None = Field(default=None, max_length=4096)


class TokenSubmission(BaseModel):
    """A one-time link's token, submitted by the page it lands on."""

    token: str = Field(min_length=1, max_length=512)


class LoginCodeSubmission(BaseModel):
    # Both unconstrained beyond a length cap, for the reason LoginRequest is: a 422 for a
    # malformed code would say which inputs are worth trying, so the use case answers 401.
    email: str = Field(max_length=320)
    code: str = Field(max_length=32)


class EmailSubmission(BaseModel):
    # Unconstrained beyond a length cap on purpose: a 422 on a malformed address would
    # answer differently from an unknown one, which is the enumeration leak this avoids.
    email: str = Field(max_length=320)


class PasswordResetRequest(TokenSubmission):
    new_password: str = Field(min_length=MIN_PASSWORD_BYTES, max_length=MAX_PASSWORD_BYTES)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(min_length=MIN_PASSWORD_BYTES, max_length=MAX_PASSWORD_BYTES)


class SessionResponse(BaseModel):
    """One live session. `is_current` is what lets a UI avoid offering "sign out this
    device" as if it were a remote one."""

    jti: str
    user_agent: str | None
    created_ip: str | None
    issued_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    is_current: bool


class SessionStatusResponse(BaseModel):
    """Always 200: not being signed in is the common cold-load case, not an error."""

    authenticated: bool
    user: UserResponse | None = None


class EmailCheckResponse(BaseModel):
    exists: bool
