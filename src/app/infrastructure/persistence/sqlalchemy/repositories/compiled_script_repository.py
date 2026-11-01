from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from src.app.domain.playbooks.entities.compiled_script import CompiledScript
from src.app.domain.playbooks.repositories.compiled_script_repository import (
    CompiledScriptRepository,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.infrastructure.blobs.postgres_blob_store import PostgresBlobStore
from src.app.infrastructure.persistence.sqlalchemy.models.compiled_script_model import (
    CompiledScriptModel,
)


class MissingScriptBlobError(RuntimeError):
    pass


if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.application.common.ports.blob_store import BlobStore


class SqlAlchemyCompiledScriptRepository(CompiledScriptRepository):
    """No update path, deliberately: a stored script is written once, and an UPDATE against this
    table should read as a defect rather than as a feature nobody uses."""

    def __init__(self, session: AsyncSession, blobs: BlobStore | None = None) -> None:
        self._session = session
        self._blobs = PostgresBlobStore(session) if blobs is None else blobs

    async def add(self, compiled: CompiledScript) -> None:
        await self._blobs.put(compiled.script.encode())
        self._session.add(
            CompiledScriptModel(
                version_id=compiled.version_id.value,
                byte_size=compiled.byte_size,
                content_hash=compiled.content_hash,
                compiler_version=compiled.compiler_version,
                gate_version=compiled.gate_version,
                created_at=compiled.created_at,
            )
        )
        # Flushed here so the foreign key is checked while the caller still knows why: deferring
        # it to COMMIT would surface the version row's absence far from the statement that
        # assumed it.
        await self._session.flush()

    async def get(self, version_id: VersionId) -> CompiledScript | None:
        model = await self._session.get(CompiledScriptModel, version_id.value)
        if model is None:
            return None
        data = await self._blobs.get(model.content_hash)
        if data is None:
            raise MissingScriptBlobError(model.content_hash)
        return CompiledScript(
            version_id=VersionId(model.version_id),
            script=data.decode(),
            byte_size=model.byte_size,
            content_hash=model.content_hash,
            compiler_version=model.compiler_version,
            gate_version=model.gate_version,
            created_at=model.created_at,
        )

    async def exists_for(self, version_ids: list[VersionId]) -> set[VersionId]:
        if not version_ids:
            return set()
        rows = await self._session.scalars(
            select(CompiledScriptModel.version_id).where(
                CompiledScriptModel.version_id.in_([v.value for v in version_ids])
            )
        )
        return {VersionId(row) for row in rows}
