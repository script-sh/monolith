from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, update

from src.app.application.common.ports.token_usage import TokenUsage
from src.app.domain.users.entities.api_token import ApiToken
from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.persistence.sqlalchemy.models.api_token_model import ApiTokenModel
from src.app.infrastructure.persistence.sqlalchemy.models.machine_model import MachineTokenModel
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def _entity(model: ApiTokenModel) -> ApiToken:
    return ApiToken(
        id=model.id,
        user_id=UserId(model.user_id),
        name=model.name,
        prefix=model.prefix,
        token_hash=model.token_hash,
        created_at=model.created_at,
        last_used_at=model.last_used_at,
        revoked_at=model.revoked_at,
    )


class SqlAlchemyApiTokenRepository(ApiTokenRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, token: ApiToken) -> ApiToken:
        model = ApiTokenModel(
            user_id=token.user_id.value,
            name=token.name,
            prefix=token.prefix,
            token_hash=token.token_hash,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _entity(model)

    async def list_for(self, user_id: UserId) -> list[ApiToken]:
        rows = await self._session.scalars(
            select(ApiTokenModel)
            .where(ApiTokenModel.user_id == user_id.value)
            .order_by(ApiTokenModel.created_at.desc(), ApiTokenModel.id.desc())
        )
        return [_entity(row) for row in rows]

    async def count_active(self, user_id: UserId) -> int:
        counted = await self._session.scalar(
            select(func.count()).where(
                ApiTokenModel.user_id == user_id.value, ApiTokenModel.revoked_at.is_(None)
            )
        )
        return int(counted or 0)

    async def revoke(self, user_id: UserId, token_id: int, at: datetime) -> bool:
        revoked = await self._session.execute(
            update(ApiTokenModel)
            .where(
                ApiTokenModel.id == token_id,
                ApiTokenModel.user_id == user_id.value,
                ApiTokenModel.revoked_at.is_(None),
            )
            .values(revoked_at=at)
            .returning(ApiTokenModel.id)
        )
        return revoked.scalar_one_or_none() is not None

    async def revoke_all(self, user_id: UserId, at: datetime) -> int:
        revoked = await self._session.execute(
            update(ApiTokenModel)
            .where(ApiTokenModel.user_id == user_id.value, ApiTokenModel.revoked_at.is_(None))
            .values(revoked_at=at)
            .returning(ApiTokenModel.id)
        )
        return len(revoked.all())

    async def find_active(self, token_hash: str) -> ApiToken | None:
        found = await self._session.scalar(
            select(ApiTokenModel)
            .join(UserModel, UserModel.id == ApiTokenModel.user_id)
            .where(
                ApiTokenModel.token_hash == token_hash,
                ApiTokenModel.revoked_at.is_(None),
                UserModel.deleted_at.is_(None),
            )
        )
        return None if found is None else _entity(found)


class SqlAlchemyTokenUsage(TokenUsage):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def touch(self, token_hash: str, at: datetime, *, machine: bool = False) -> None:
        model: type[ApiTokenModel | MachineTokenModel] = (
            MachineTokenModel if machine else ApiTokenModel
        )
        async with self._session_factory.begin() as session:
            await session.execute(
                update(model).where(model.token_hash == token_hash).values(last_used_at=at)
            )
