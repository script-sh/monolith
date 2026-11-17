from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB

from src.app.domain.assistant.chat import Chat, ChatRepository, NewChat, Part, person_body
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy import RowMapping
    from sqlalchemy.ext.asyncio import AsyncSession

_COLUMNS: Final = (
    "s.id, s.workspace_id, s.user_id, s.operator_id, s.title, s.state, s.pause_reason, "
    "s.spent_usd, s.created_at, s.last_activity_at"
)
_VISIBLE: Final = (
    f"SELECT {_COLUMNS} FROM assistant.sessions s "
    "JOIN workspace_members m ON m.workspace_id = s.workspace_id AND m.user_id = s.user_id "
    "JOIN users u ON u.id = s.user_id AND u.deleted_at IS NULL "
    "JOIN workspaces w ON w.id = s.workspace_id AND w.deleted_at IS NULL "
    "WHERE s.deleted_at IS NULL AND s.user_id = :user "
)
_APPEND: Final = text(
    "INSERT INTO assistant.messages (session_id, seq, workspace_id, role, kind, body) "
    "VALUES (:session, :seq, :workspace, 'person', 'text', :body)"
).bindparams(bindparam("body", type_=JSONB))


def _chat(row: RowMapping) -> Chat:
    return Chat(
        id=row["id"],
        workspace_id=WorkspaceId(row["workspace_id"]),
        user_id=row["user_id"],
        operator_id=row["operator_id"],
        title=row["title"],
        state=row["state"],
        pause_reason=row["pause_reason"],
        spent_usd=row["spent_usd"],
        created_at=row["created_at"],
        last_activity_at=row["last_activity_at"],
    )


class SqlAlchemyChatRepository(ChatRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, chat: NewChat) -> None:
        await self._session.execute(
            text(
                "INSERT INTO assistant.sessions (id, workspace_id, user_id, operator_id, title, "
                "state, allotment_usd, allotment_tokens, grant_usd, grant_tokens) "
                "VALUES (:id, :workspace, :user, :operator, :title, 'active', :usd, :tokens, "
                ":usd, :tokens)"
            ),
            {
                "id": chat.id,
                "workspace": chat.workspace_id.value,
                "user": chat.user_id,
                "operator": chat.operator_id,
                "title": chat.title,
                "usd": chat.allotment_usd,
                "tokens": chat.allotment_tokens,
            },
        )

    async def visible(
        self, session_id: uuid.UUID, user_id: int, *, lock: bool = False
    ) -> Chat | None:
        query = f"{_VISIBLE} AND s.id = :id" + (" FOR UPDATE OF s" if lock else "")
        row = (
            (await self._session.execute(text(query), {"id": session_id, "user": user_id}))
            .mappings()
            .first()
        )
        return None if row is None else _chat(row)

    async def list_for(
        self, workspace_id: WorkspaceId, user_id: int, limit: int, before: datetime | None
    ) -> list[Chat]:
        query = text(
            f"{_VISIBLE} AND s.workspace_id = :workspace "
            "AND (CAST(:before AS timestamptz) IS NULL OR s.last_activity_at < :before) "
            "ORDER BY s.last_activity_at DESC, s.id DESC LIMIT :limit"
        )
        rows = await self._session.execute(
            query,
            {"workspace": workspace_id.value, "user": user_id, "before": before, "limit": limit},
        )
        return [_chat(row) for row in rows.mappings()]

    async def rename(self, session_id: uuid.UUID, title: str) -> None:
        await self._session.execute(
            text(
                "UPDATE assistant.sessions SET title = :title, title_set_by_person = true "
                "WHERE id = :id"
            ),
            {"id": session_id, "title": title},
        )

    async def delete(self, session_id: uuid.UUID) -> None:
        await self._session.execute(
            text(
                "UPDATE assistant.sessions SET deleted_at = now(), state = 'ended', "
                "ended_at = COALESCE(ended_at, now()) WHERE id = :id"
            ),
            {"id": session_id},
        )
        await self._session.execute(
            text(
                "UPDATE assistant.wakeups SET state = 'done', lease_token = NULL "
                "WHERE session_id = :id AND state IN ('queued', 'running')"
            ),
            {"id": session_id},
        )

    async def request_stop(self, session_id: uuid.UUID) -> None:
        await self._session.execute(
            text(
                "UPDATE assistant.sessions SET stop_requested_at = now() "
                "WHERE id = :id AND state = 'active'"
            ),
            {"id": session_id},
        )

    async def clear_stop(self, session_id: uuid.UUID) -> None:
        await self._session.execute(
            text("UPDATE assistant.sessions SET stop_requested_at = NULL WHERE id = :id"),
            {"id": session_id},
        )

    async def append_person(self, chat: Chat, message: str, context: dict[str, Any] | None) -> int:
        seq = (
            await self._session.execute(
                text(
                    "UPDATE assistant.sessions SET last_seq = last_seq + 1, "
                    "last_activity_at = now() WHERE id = :id RETURNING last_seq"
                ),
                {"id": chat.id},
            )
        ).scalar_one()
        body = person_body(message, context)
        await self._session.execute(
            _APPEND,
            {"session": chat.id, "seq": seq, "workspace": chat.workspace_id.value, "body": body},
        )
        return int(seq)

    async def enqueue_wakeup(self, chat: Chat) -> None:
        await self._session.execute(
            text(
                "INSERT INTO assistant.wakeups (id, session_id, workspace_id, user_id, state) "
                "VALUES (:id, :session, :workspace, :user, 'queued') "
                "ON CONFLICT (session_id) WHERE state = 'queued' DO NOTHING"
            ),
            {
                "id": uuid.uuid7(),
                "session": chat.id,
                "workspace": chat.workspace_id.value,
                "user": chat.user_id,
            },
        )

    async def continue_paused(self, session_id: uuid.UUID) -> bool:
        resumed = await self._session.execute(
            text("SELECT assistant.continue_paused(:id)"), {"id": session_id}
        )
        return bool(resumed.scalar_one())

    async def parts_after(self, session_id: uuid.UUID, after: int, limit: int) -> list[Part]:
        rows = await self._session.execute(
            text(
                "SELECT seq, turn_id, role, agent, kind, body, created_at, answers_seq "
                "FROM assistant.messages WHERE session_id = :id AND seq > :after "
                "ORDER BY seq LIMIT :limit"
            ),
            {"id": session_id, "after": after, "limit": limit},
        )
        return [Part(**row) for row in rows.mappings()]
