from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from src.app.domain.users.value_objects.email import MAX_EMAIL_LENGTH
from src.app.domain.users.value_objects.password import MAX_PASSWORD_BYTES, MIN_PASSWORD_BYTES
from src.app.domain.users.value_objects.username import (
    MAX_USERNAME_LENGTH,
    MIN_USERNAME_LENGTH,
)

# Bounds are bytes, but Pydantic counts characters; the value object enforces the real
# limit. This one only keeps a megabyte of text from reaching bcrypt as a CPU cost.
_MAX_PASSWORD_CHARACTERS = MAX_PASSWORD_BYTES


class RegisterRequest(BaseModel):
    email: EmailStr = Field(max_length=MAX_EMAIL_LENGTH)
    password: str = Field(min_length=MIN_PASSWORD_BYTES, max_length=_MAX_PASSWORD_CHARACTERS)
    # Required: the handle is a public identity, and minting one for the user later would
    # seed the namespace with machine noise nobody wants in a shareable URL.
    username: str = Field(
        min_length=MIN_USERNAME_LENGTH,
        max_length=MAX_USERNAME_LENGTH,
        pattern=r"^[A-Za-z0-9_-]+$",
    )


class LoginRequest(BaseModel):
    # Deliberately unconstrained: rejecting a malformed address here would answer 422
    # and reveal which inputs are worth trying, so the use case returns 401 instead.
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


class UserResponse(BaseModel):
    id: int
    email: str
    username: str | None
    email_verified_at: datetime | None
    created_at: datetime


class PublicProfileResponse(BaseModel):
    """What a visitor may see: no email, no verification state."""

    username: str
    joined_at: datetime


class DeactivateRequest(BaseModel):
    """The password is re-checked, so losing an account needs more than a stolen token."""

    password: str = Field(max_length=1024)
