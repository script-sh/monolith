from src.app.domain.users.entities.refresh_token import RefreshToken
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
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
        revoked_reason=(RevocationReason(model.revoked_reason) if model.revoked_reason else None),
        user_agent=model.user_agent,
        # psycopg hands back an IPv4Address/IPv6Address for an inet column; the domain
        # deals in strings and must not learn a driver type.
        created_ip=str(model.created_ip) if model.created_ip is not None else None,
        last_used_at=model.last_used_at,
    )


def to_model(token: RefreshToken) -> RefreshTokenModel:
    return RefreshTokenModel(
        jti=token.jti.value,
        user_id=token.user_id.value,
        issued_at=token.issued_at,
        expires_at=token.expires_at,
        revoked_at=token.revoked_at,
        revoked_reason=token.revoked_reason.value if token.revoked_reason else None,
        user_agent=token.user_agent,
        created_ip=token.created_ip,
        last_used_at=token.last_used_at,
    )
