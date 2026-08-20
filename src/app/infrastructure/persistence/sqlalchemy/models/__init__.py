"""Importing every model here is what lets Alembic autogenerate see the full metadata."""

from src.app.infrastructure.persistence.sqlalchemy.models.refresh_token_model import (
    RefreshTokenModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.retired_username_model import (
    RetiredUsernameModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

__all__ = ["RefreshTokenModel", "RetiredUsernameModel", "UserModel"]
