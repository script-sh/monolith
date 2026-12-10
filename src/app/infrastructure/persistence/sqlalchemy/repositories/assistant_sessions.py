from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sqlalchemy import text

from src.app.application.common.ports.assistant_sessions import AssistantSessions, LiveSession
from src.app.domain.ai.chat_models import ModelRef
from src.app.domain.assistant.mode import ChatMode, leased_effort, leased_mode
from src.app.domain.workspaces.value_objects import Role, WorkspaceId

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

_SESSION: Final = (
    "SELECT s.id, s.workspace_id, s.operator_id, s.user_id, m.role, s.state, "
    "s.stop_requested_at IS NOT NULL AS stop_requested, "
    "(s.spent_usd >= s.allotment_usd "
    "OR s.spent_input_tokens + s.spent_output_tokens >= s.allotment_tokens) AS over_allotment"
)
_FROM: Final = (
    " FROM assistant.sessions s "
    "JOIN workspace_members m ON m.workspace_id = s.workspace_id AND m.user_id = s.user_id "
    "JOIN users u ON u.id = s.user_id AND u.deleted_at IS NULL "
    "JOIN workspaces w ON w.id = s.workspace_id AND w.deleted_at IS NULL "
)
_LIVE: Final = text(
    _SESSION
    + ", NULL AS turn_started_at, NULL AS message_seq, false AS choice_lost, 'normal' AS mode, "
    "NULL::jsonb AS model, NULL AS effort" + _FROM + "WHERE s.id = :id AND s.deleted_at IS NULL"
)


_LEASED: Final = text(
    _SESSION + ", k.created_at AS turn_started_at, k.message_seq, "
    "(k.message_seq IS NOT NULL AND p.seq IS NULL) AS choice_lost, "
    "CASE WHEN k.message_seq IS NULL THEN 'normal' WHEN p.seq IS NULL THEN 'ask' "
    "ELSE COALESCE(p.body ->> 'mode', 'normal') END AS mode, "
    "p.body -> 'model' AS model, p.body ->> 'effort' AS effort"
    + _FROM
    + "JOIN assistant.wakeups k ON k.session_id = s.id AND k.lease_token = :lease "
    "AND k.state = 'running' AND k.lease_until > now() "
    "LEFT JOIN assistant.messages p ON p.session_id = s.id AND p.seq = k.message_seq "
    "AND p.role = 'person' "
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

    async def live(
        self, session_id: uuid.UUID, lease_token: uuid.UUID | None = None
    ) -> LiveSession | None:
        if lease_token is None:
            found = await self._session.execute(_LIVE, {"id": session_id})
        else:
            found = await self._session.execute(_LEASED, {"id": session_id, "lease": lease_token})
        row = found.mappings().first()
        if row is None:
            return None
        raw_model = row["model"]
        model = None if raw_model is None else ModelRef.from_body(raw_model)
        lost = bool(row["choice_lost"]) or (raw_model is not None and model is None)
        return LiveSession(
            session_id=row["id"],
            workspace_id=WorkspaceId(row["workspace_id"]),
            operator_id=row["operator_id"],
            user_id=row["user_id"],
            role=Role(row["role"]),
            state=row["state"],
            stop_requested=bool(row["stop_requested"]),
            over_allotment=bool(row["over_allotment"]),
            lease_token=lease_token,
            turn_started_at=row["turn_started_at"],
            mode=ChatMode.ASK if lost else leased_mode(row["mode"]),
            message_seq=row["message_seq"],
            choice_lost=lost,
            model=model,
            effort=leased_effort(row["effort"]),
        )

    async def refusals(self, operator_id: uuid.UUID, code: str, limit: int) -> dict[uuid.UUID, int]:
        rows = await self._session.execute(
            text(
                "SELECT m.session_id, count(*) AS refused FROM assistant.messages m "
                "JOIN assistant.sessions s ON s.id = m.session_id "
                "WHERE s.operator_id = :operator AND m.role = 'assistant' AND m.kind = 'tool' "
                "AND m.body ->> 'code' = :code GROUP BY m.session_id "
                "ORDER BY refused DESC, m.session_id LIMIT :limit"
            ),
            {"operator": operator_id, "code": code, "limit": limit},
        )
        return {row.session_id: int(row.refused) for row in rows}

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
