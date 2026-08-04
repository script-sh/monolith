from src.app.domain.users.entities.refresh_token import RefreshToken
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.persistence.sqlalchemy.models.refresh_token_model import (
    RefreshTokenModel,
)


def to_domain(model: RefreshTokenModel) -> RefreshToken:
    return RefreshToken(
        jti=TokenJti(model.jti),
        user_id=UserId(model.user_id),
        issued_at=model.issued_at,
        expires_at=model.expires_at,
        revoked_at=model.revoked_at,
    )


def to_model(token: RefreshToken) -> RefreshTokenModel:
    return RefreshTokenModel(
        jti=token.jti.value,
        user_id=token.user_id.value,
        issued_at=token.issued_at,
        expires_at=token.expires_at,
        revoked_at=token.revoked_at,
    )
