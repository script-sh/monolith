from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from src.app.domain.users.errors.user_errors import IdentityTakenError, ProviderAlreadyLinkedError
from src.app.domain.users.identities.identity import IdentityRepository, LinkedIdentity, Provider
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.persistence.sqlalchemy.models.identity_model import UserIdentityModel

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_CONSTRAINT_ERRORS = {
    "uq_user_identities_provider_provider_user_id": IdentityTakenError,
    "uq_user_identities_user_id_provider": ProviderAlreadyLinkedError,
}


class SqlAlchemyIdentityRepository(IdentityRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def owner(self, provider: Provider, subject: str) -> UserId | None:
        user_id = await self._session.scalar(
            select(UserIdentityModel.user_id).where(
                UserIdentityModel.provider == provider.value,
                UserIdentityModel.provider_user_id == subject,
            )
        )
        return None if user_id is None else UserId(user_id)

    async def for_user(self, user_id: UserId) -> list[LinkedIdentity]:
        rows = await self._session.scalars(
            select(UserIdentityModel)
            .where(UserIdentityModel.user_id == user_id.value)
            .order_by(UserIdentityModel.provider)
        )
        return [
            LinkedIdentity(
                user_id=UserId(row.user_id),
                provider=Provider(row.provider),
                subject=row.provider_user_id,
                login=row.login,
                created_at=row.created_at,
            )
            for row in rows
        ]

    async def add(self, identity: LinkedIdentity) -> None:
        try:
            async with self._session.begin_nested():
                self._session.add(
                    UserIdentityModel(
                        user_id=identity.user_id.value,
                        provider=identity.provider.value,
                        provider_user_id=identity.subject,
                        login=identity.login,
                        created_at=identity.created_at,
                    )
                )
                await self._session.flush()
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            error = _CONSTRAINT_ERRORS.get(str(constraint))
            if error is None:
                raise
            raise error from exc

    async def remove(self, user_id: UserId, provider: Provider) -> bool:
        result = await self._session.execute(
            delete(UserIdentityModel)
            .where(
                UserIdentityModel.user_id == user_id.value,
                UserIdentityModel.provider == provider.value,
            )
            .returning(UserIdentityModel.id)
        )
        return result.first() is not None

    async def remove_all(self, user_id: UserId) -> int:
        result = await self._session.execute(
            delete(UserIdentityModel)
            .where(UserIdentityModel.user_id == user_id.value)
            .returning(UserIdentityModel.id)
        )
        return len(result.all())
