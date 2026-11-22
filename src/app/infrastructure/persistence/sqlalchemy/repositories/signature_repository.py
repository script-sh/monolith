from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.domain.playbooks.repositories.signature_repository import (
    StoredSignature,
    VersionSignatureRepository,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.infrastructure.persistence.sqlalchemy.models.compiled_script_model import (
    CompiledScriptModel,
    VersionSignatureModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookVersionModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import (
    VersionApprovalModel,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class SqlAlchemyVersionSignatureRepository(VersionSignatureRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, version_id: VersionId, key_id: str, signature: str) -> None:
        await self._session.execute(
            insert(VersionSignatureModel)
            .values(version_id=version_id.value, key_id=key_id, signature=signature)
            .on_conflict_do_nothing(index_elements=[VersionSignatureModel.version_id])
        )

    async def get(self, version_id: VersionId) -> StoredSignature | None:
        row = (
            await self._session.execute(
                select(VersionSignatureModel.key_id, VersionSignatureModel.signature).where(
                    VersionSignatureModel.version_id == version_id.value
                )
            )
        ).first()
        return None if row is None else StoredSignature(key_id=row[0], signature=row[1])

    async def servable_unsigned(self, after: VersionId | None, limit: int) -> list[VersionId]:
        blocked = (
            select(VersionApprovalModel.version_id)
            .where(
                VersionApprovalModel.version_id == PlaybookVersionModel.id,
                VersionApprovalModel.state.in_(
                    [ApprovalState.PENDING.value, ApprovalState.REJECTED.value]
                ),
            )
            .exists()
        )
        signed = exists().where(VersionSignatureModel.version_id == PlaybookVersionModel.id)
        statement = (
            select(PlaybookVersionModel.id)
            .join(CompiledScriptModel, CompiledScriptModel.version_id == PlaybookVersionModel.id)
            .where(PlaybookVersionModel.revoked_at.is_(None), ~blocked, ~signed)
            .order_by(PlaybookVersionModel.id)
            .limit(limit)
        )
        if after is not None:
            statement = statement.where(PlaybookVersionModel.id > after.value)
        return [VersionId(row) for row in await self._session.scalars(statement)]
