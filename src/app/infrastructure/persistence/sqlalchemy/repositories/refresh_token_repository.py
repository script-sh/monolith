from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, update

from src.app.domain.users.repositories.refresh_token_repository import RefreshTokenRepository
from src.app.infrastructure.persistence.sqlalchemy.mappers.refresh_token_mapper import (
    to_domain,
    to_model,
)
from src.app.infrastructure.persistence.sqlalchemy.models.refresh_token_model import (
    RefreshTokenModel,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.users.entities.refresh_token import RefreshToken
    from src.app.domain.users.value_objects.token_jti import TokenJti
    from src.app.domain.users.value_objects.user_id import UserId


class SqlAlchemyRefreshTokenRepository(RefreshTokenRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, token: RefreshToken) -> None:
        self._session.add(to_model(token))
        await self._session.flush()

    async def get(self, jti: TokenJti) -> RefreshToken | None:
        model = await self._session.get(RefreshTokenModel, jti.value)
        return to_domain(model) if model else None

    async def revoke(self, jti: TokenJti) -> bool:
        """One conditional update: losing the race means the token was already rotated."""
        revoked = await self._session.execute(
            update(RefreshTokenModel)
            .where(
                RefreshTokenModel.jti == jti.value,
                RefreshTokenModel.revoked_at.is_(None),
            )
            .values(revoked_at=func.now())
            .returning(RefreshTokenModel.jti)
        )
        return revoked.scalar_one_or_none() is not None

    async def revoke_all_for_user(self, user_id: UserId) -> int:
        revoked = await self._session.execute(
            update(RefreshTokenModel)
            .where(
                RefreshTokenModel.user_id == user_id.value,
                RefreshTokenModel.revoked_at.is_(None),
            )
            .values(revoked_at=func.now())
            .returning(RefreshTokenModel.jti)
        )
        return len(revoked.scalars().all())
