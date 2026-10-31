from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.users.mfa.repository import MfaRecord, MfaRepository
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.persistence.sqlalchemy.models.mfa_model import (
    MfaRecoveryCodeModel,
    UserMfaModel,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession


class SqlAlchemyMfaRepository(MfaRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: UserId) -> MfaRecord | None:
        model = await self._session.get(UserMfaModel, user_id.value)
        if model is None:
            return None
        return MfaRecord(
            user_id=UserId(model.user_id),
            ciphertext=model.secret_ciphertext,
            enabled_at=model.enabled_at,
            last_step=model.last_step,
        )

    async def save_pending(self, user_id: UserId, ciphertext: bytes) -> None:
        statement = insert(UserMfaModel).values(user_id=user_id.value, secret_ciphertext=ciphertext)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[UserMfaModel.user_id],
                set_={"secret_ciphertext": ciphertext, "last_step": None},
                where=UserMfaModel.enabled_at.is_(None),
            )
        )

    async def enable(self, user_id: UserId, at: datetime, step: int, digests: list[str]) -> None:
        await self._session.execute(
            update(UserMfaModel)
            .where(UserMfaModel.user_id == user_id.value)
            .values(enabled_at=at, last_step=step)
        )
        await self.replace_recovery_codes(user_id, digests)

    async def advance(self, user_id: UserId, step: int) -> bool:
        result = await self._session.execute(
            update(UserMfaModel)
            .where(
                UserMfaModel.user_id == user_id.value,
                func.coalesce(UserMfaModel.last_step, -1) < step,
            )
            .values(last_step=step)
            .returning(UserMfaModel.user_id)
        )
        return result.scalar_one_or_none() is not None

    async def spend_recovery_code(self, user_id: UserId, digest: str, at: datetime) -> bool:
        result = await self._session.execute(
            update(MfaRecoveryCodeModel)
            .where(
                MfaRecoveryCodeModel.user_id == user_id.value,
                MfaRecoveryCodeModel.code_hash == digest,
                MfaRecoveryCodeModel.used_at.is_(None),
            )
            .values(used_at=at)
            .returning(MfaRecoveryCodeModel.id)
        )
        return result.scalar_one_or_none() is not None

    async def replace_recovery_codes(self, user_id: UserId, digests: list[str]) -> None:
        await self._session.execute(
            delete(MfaRecoveryCodeModel).where(MfaRecoveryCodeModel.user_id == user_id.value)
        )
        self._session.add_all(
            MfaRecoveryCodeModel(user_id=user_id.value, code_hash=digest) for digest in digests
        )
        await self._session.flush()

    async def recovery_codes_left(self, user_id: UserId) -> int:
        return (
            await self._session.scalar(
                select(func.count())
                .select_from(MfaRecoveryCodeModel)
                .where(
                    MfaRecoveryCodeModel.user_id == user_id.value,
                    MfaRecoveryCodeModel.used_at.is_(None),
                )
            )
            or 0
        )

    async def delete(self, user_id: UserId) -> None:
        await self._session.execute(
            delete(MfaRecoveryCodeModel).where(MfaRecoveryCodeModel.user_id == user_id.value)
        )
        await self._session.execute(
            delete(UserMfaModel).where(UserMfaModel.user_id == user_id.value)
        )
