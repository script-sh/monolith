from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Select, delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from src.app.domain.users.errors.user_errors import (
    EmailAlreadyTakenError,
    UsernameAlreadyTakenError,
)
from src.app.domain.users.repositories.user_repository import UserRepository
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.persistence.sqlalchemy.mappers.user_mapper import to_domain, to_model
from src.app.infrastructure.persistence.sqlalchemy.models.retired_username_model import (
    RetiredUsernameModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    from src.app.domain.users.entities.user import User
    from src.app.domain.users.value_objects.email import Email
    from src.app.domain.users.value_objects.username import Username

_CONSTRAINT_ERRORS = {
    "uq_users_email": EmailAlreadyTakenError,
    "uq_users_username": UsernameAlreadyTakenError,
    "uq_users_confusable_skeleton": UsernameAlreadyTakenError,
}


def translate_integrity_error(exc: IntegrityError) -> Exception:
    """Covers the race a use-case pre-check cannot: two concurrent registrations."""
    constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
    error = _CONSTRAINT_ERRORS.get(str(constraint))
    return error() if error else exc


class SqlAlchemyUserRepository(UserRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, user_id: UserId) -> User | None:
        return await self._fetch_active(select(UserModel).where(UserModel.id == user_id.value))

    async def get_by_email(self, email: Email) -> User | None:
        return await self._fetch_active(select(UserModel).where(UserModel.email == email.value))

    async def email_exists(self, email: Email) -> bool:
        """Includes soft-deleted rows: the constraint is global, so their address stays taken."""
        return await self._exists(UserModel.email == email.value)

    async def username_exists(self, username: Username) -> bool:
        return await self._exists(UserModel.username == username.value)

    async def get_by_username(self, username: Username) -> User | None:
        return await self._fetch_active(
            select(UserModel).where(UserModel.username == username.value)
        )

    async def find_deactivated_by_email(self, email: Email) -> User | None:
        return await self._fetch_deactivated(UserModel.email == email.value)

    async def find_deactivated_by_id(self, user_id: UserId) -> User | None:
        return await self._fetch_deactivated(UserModel.id == user_id.value)

    async def username_retired(self, username: Username) -> bool:
        statement = select(
            select(RetiredUsernameModel.username)
            .where(RetiredUsernameModel.username == username.value)
            .exists()
        )
        return bool(await self._session.scalar(statement))

    async def confusable_exists(self, username: Username) -> bool:
        """Checked against both tables: a retired handle's look-alike would still be taken
        for the departed account."""
        if await self._exists(UserModel.confusable_skeleton == username.skeleton):
            return True
        statement = select(
            select(RetiredUsernameModel.username)
            .where(RetiredUsernameModel.confusable_skeleton == username.skeleton)
            .exists()
        )
        return bool(await self._session.scalar(statement))

    async def update(self, user: User) -> None:
        """Writes the mutable columns of an already-persisted user. to_domain() hands back a
        detached entity rather than a tracked row, so without this an in-place change - a new
        password, a verified address, a deactivation - would be silently discarded."""
        if user.id is None:
            raise ValueError("A user must be persisted before it can be updated.")
        statement = (
            update(UserModel)
            .where(UserModel.id == user.id.value)
            .values(
                email=user.email.value,
                username=user.username.value if user.username else None,
                password_hash=user.password_hash.value if user.password_hash else None,
                email_verified_at=user.email_verified_at,
                username_claimed_at=user.username_claimed_at,
                confusable_skeleton=user.username.skeleton if user.username else None,
                updated_at=user.updated_at,
                deleted_at=user.deleted_at,
                onboarding_intent=(
                    None if user.onboarding_intent is None else user.onboarding_intent.value
                ),
            )
        )
        try:
            await self._session.execute(statement)
        except IntegrityError as exc:
            raise translate_integrity_error(exc) from exc

    async def list_purgeable(self, cutoff: datetime, limit: int) -> list[User]:
        statement = (
            select(UserModel)
            .where(UserModel.deleted_at.is_not(None), UserModel.deleted_at < cutoff)
            .order_by(UserModel.deleted_at)
            .limit(limit)
        )
        return [to_domain(model) for model in (await self._session.scalars(statement)).all()]

    async def hard_delete(self, user_id: UserId) -> None:
        await self._session.execute(delete(UserModel).where(UserModel.id == user_id.value))

    async def retire_username(self, username: Username) -> None:
        """ON CONFLICT DO NOTHING keeps a re-run from failing on a handle already retired."""
        await self._session.execute(
            pg_insert(RetiredUsernameModel)
            .values(username=username.value, confusable_skeleton=username.skeleton)
            .on_conflict_do_nothing(index_elements=["username"])
        )

    async def add(self, user: User) -> User:
        model = to_model(user)
        self._session.add(model)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise translate_integrity_error(exc) from exc
        user.id = UserId(model.id)
        return user

    async def _fetch_deactivated(self, criterion: ColumnElement[bool]) -> User | None:
        """The one query shape that looks past the soft delete, kept beside _fetch_active so
        the pair is visible together."""
        statement = select(UserModel).where(criterion, UserModel.deleted_at.is_not(None))
        model = (await self._session.scalars(statement)).first()
        return to_domain(model) if model else None

    async def _fetch_active(self, statement: Select[tuple[UserModel]]) -> User | None:
        """Filtered here, not per query, so no read can forget to hide deleted users."""
        active = statement.where(UserModel.deleted_at.is_(None))
        model = (await self._session.scalars(active)).first()
        return to_domain(model) if model else None

    async def _exists(self, criterion: ColumnElement[bool]) -> bool:
        statement = select(select(UserModel.id).where(criterion).exists())
        return bool(await self._session.scalar(statement))
