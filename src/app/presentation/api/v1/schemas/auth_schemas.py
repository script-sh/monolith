from typing import Literal

from pydantic import BaseModel, Field


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class RefreshRequest(BaseModel):
    """Body fallback for clients without a cookie jar; browsers send the cookie instead."""

    refresh_token: str | None = Field(default=None, max_length=4096)
