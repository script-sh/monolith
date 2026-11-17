from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from src.app.application.common.ports.assistant_keys import AssistantKeys

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.value_objects import WorkspaceId


class SqlAlchemyAssistantKeys(AssistantKeys):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def sealed_operator(self, workspace_id: WorkspaceId) -> uuid.UUID | None:
        found = await self._session.execute(
            text("SELECT operator_id FROM assistant.operator_keys WHERE workspace_id = :workspace"),
            {"workspace": workspace_id.value},
        )
        return found.scalar_one_or_none()

    async def store(self, workspace_id: WorkspaceId, operator_id: uuid.UUID, sealed: bytes) -> None:
        await self._session.execute(
            text(
                "INSERT INTO assistant.operator_keys (workspace_id, operator_id, sealed) "
                "VALUES (:workspace, :operator, :sealed) "
                "ON CONFLICT (workspace_id) DO UPDATE SET operator_id = EXCLUDED.operator_id, "
                "sealed = EXCLUDED.sealed, created_at = now()"
            ),
            {"workspace": workspace_id.value, "operator": operator_id, "sealed": sealed},
        )
