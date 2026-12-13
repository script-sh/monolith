from datetime import datetime
from typing import Literal
from uuid import UUID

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


class MfaChallengeResponse(BaseModel):
    """`MFA_SPEC.md` M4: the first factor passed; send a code with this token to
    `/auth/mfa/verify`. No session yet."""

    mfa_required: Literal[True] = True
    mfa_token: str
    expires_in: int


class MfaVerifyRequest(BaseModel):
    mfa_token: str = Field(max_length=128)
    # An app code or a recovery code; unconstrained beyond a cap so a malformed one is a wrong
    # one, the same 401.
    code: str = Field(max_length=32)


class ReauthenticationRequest(BaseModel):
    """Proof that the owner is at the keyboard, for what a stolen access token must not be able
    to do. `password` for an account with one; otherwise `code` - a current authenticator or
    recovery code when two-factor is on, else a sign-in code mailed by `/auth/otp/request`."""

    password: str | None = Field(default=None, max_length=1024)
    code: str | None = Field(default=None, max_length=64)


class MfaCodeRequest(BaseModel):
    code: str = Field(max_length=32)


class MfaStatusResponse(BaseModel):
    enabled: bool
    enabled_at: datetime | None
    recovery_codes_left: int


class MfaSetupResponse(BaseModel):
    """Shown once; the secret is never returned again."""

    secret: str
    otpauth_uri: str


class RecoveryCodesResponse(BaseModel):
    """Shown once; only hashes are kept."""

    recovery_codes: list[str]


class OAuthProvidersResponse(BaseModel):
    providers: list[Literal["github", "google"]]


class OAuthStartResponse(BaseModel):
    authorize_url: str


class OAuthFinishRequest(BaseModel):
    """What the provider put in the query of the page it sent the browser back to."""

    code: str = Field(min_length=1, max_length=512)
    state: str = Field(min_length=1, max_length=128)


class HandoffRequest(BaseModel):
    organization_id: UUID | None = None


class HandoffResponse(BaseModel):
    """The code is also in `url`'s fragment; the `handoff_binding` cookie set with it is what
    makes it redeemable, and only in this browser."""

    code: str
    expires_in: int
    url: str


class HandoffExchangeRequest(BaseModel):
    code: str = Field(max_length=128)


class HandoffSessionResponse(AccessTokenResponse):
    organization_id: UUID | None
