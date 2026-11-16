from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sqlalchemy import text

from src.app.application.common.ports.assistant_sessions import AssistantSessions, LiveSession
from src.app.domain.workspaces.value_objects import Role, WorkspaceId

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

_LIVE: Final = text(
    "SELECT s.id, s.workspace_id, s.operator_id, s.user_id, m.role, s.state, "
    "s.stop_requested_at IS NOT NULL AS stop_requested, "
    "(s.spent_usd >= s.allotment_usd "
    "OR s.spent_input_tokens + s.spent_output_tokens >= s.allotment_tokens) AS over_allotment "
    "FROM assistant.sessions s "
    "JOIN workspace_members m ON m.workspace_id = s.workspace_id AND m.user_id = s.user_id "
    "JOIN users u ON u.id = s.user_id AND u.deleted_at IS NULL "
    "JOIN workspaces w ON w.id = s.workspace_id AND w.deleted_at IS NULL "
    "WHERE s.id = :id AND s.deleted_at IS NULL"
)


_PAUSE: Final = text(
    "UPDATE assistant.sessions SET state = 'paused', pause_reason = :reason, "
    "paused_at_seq = last_seq WHERE id = :id AND state = 'active' AND deleted_at IS NULL "
    "RETURNING id"
)


class SqlAlchemyAssistantSessions(AssistantSessions):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def live(self, session_id: uuid.UUID) -> LiveSession | None:
        row = (await self._session.execute(_LIVE, {"id": session_id})).mappings().first()
        if row is None:
            return None
        return LiveSession(
            session_id=row["id"],
            workspace_id=WorkspaceId(row["workspace_id"]),
            operator_id=row["operator_id"],
            user_id=row["user_id"],
            role=Role(row["role"]),
            state=row["state"],
            stop_requested=bool(row["stop_requested"]),
            over_allotment=bool(row["over_allotment"]),
        )

    async def pause(self, session_id: uuid.UUID, reason: str) -> bool:
        paused = await self._session.execute(_PAUSE, {"id": session_id, "reason": reason[:40]})
        return paused.first() is not None

    async def end_all(self, workspace_id: WorkspaceId) -> int:
        rows = await self._session.execute(
            text(
                "UPDATE assistant.sessions SET state = 'ended', ended_at = now() "
                "WHERE workspace_id = :workspace AND state <> 'ended' RETURNING id"
            ),
            {"workspace": workspace_id.value},
        )
        return len(rows.all())

    async def forget_key(self, workspace_id: WorkspaceId) -> None:
        await self._session.execute(
            text("DELETE FROM assistant.operator_keys WHERE workspace_id = :workspace"),
            {"workspace": workspace_id.value},
        )
