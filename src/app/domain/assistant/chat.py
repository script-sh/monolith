from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.assistant.access_mode import AccessMode
from src.app.domain.assistant.errors import InvalidMessageError, InvalidTitleError

if TYPE_CHECKING:
    import uuid
    from datetime import datetime
    from decimal import Decimal

    from src.app.domain.workspaces.value_objects import WorkspaceId

TITLE_WORDS_LIMIT: Final = 80
MAX_TITLE: Final = 200
MAX_TEXT: Final = 4000
PAGE_DEFAULT: Final = 30
PAGE_MAX: Final = 100
PARTS_PAGE: Final = 200
ELLIPSIS: Final = "\N{HORIZONTAL ELLIPSIS}"
MESSAGE_SCHEMA: Final = 1


@dataclass(frozen=True, slots=True)
class Chat:
    id: uuid.UUID
    workspace_id: WorkspaceId
    user_id: int
    operator_id: uuid.UUID
    title: str
    state: str
    pause_reason: str | None
    spent_usd: Decimal
    created_at: datetime
    last_activity_at: datetime


@dataclass(frozen=True, slots=True)
class NewChat:
    id: uuid.UUID
    workspace_id: WorkspaceId
    user_id: int
    operator_id: uuid.UUID
    title: str
    allotment_usd: Decimal
    allotment_tokens: int


@dataclass(frozen=True, slots=True)
class Part:
    seq: int
    turn_id: uuid.UUID | None
    role: str
    agent: str | None
    kind: str
    body: dict[str, Any]
    created_at: datetime
    answers_seq: int | None


def clean_text(text: str) -> str:
    cleaned = text.strip()
    if not cleaned or len(cleaned) > MAX_TEXT:
        raise InvalidMessageError
    return cleaned


def clean_title(title: str) -> str:
    cleaned = " ".join(title.split())
    if not cleaned or len(cleaned) > MAX_TITLE:
        raise InvalidTitleError
    return cleaned


def title_from(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= TITLE_WORDS_LIMIT:
        return collapsed
    cut = collapsed[:TITLE_WORDS_LIMIT]
    if collapsed[TITLE_WORDS_LIMIT] != " ":
        boundary = cut.rfind(" ")
        if boundary > 0:
            cut = cut[:boundary]
    return cut.rstrip() + ELLIPSIS


def person_body(
    text: str, context: dict[str, Any] | None, access_mode: AccessMode = AccessMode.NORMAL
) -> dict[str, Any]:
    body: dict[str, Any] = {"schema": MESSAGE_SCHEMA, "text": text}
    if context is not None:
        body["context"] = context
    if access_mode is not AccessMode.NORMAL:
        body["access_mode"] = access_mode.value
    return body


class ChatRepository(ABC):
    @abstractmethod
    async def add(self, chat: NewChat) -> None: ...

    @abstractmethod
    async def visible(
        self, session_id: uuid.UUID, user_id: int, *, lock: bool = False
    ) -> Chat | None: ...

    @abstractmethod
    async def list_for(
        self, workspace_id: WorkspaceId, user_id: int, limit: int, before: datetime | None
    ) -> list[Chat]: ...

    @abstractmethod
    async def rename(self, session_id: uuid.UUID, title: str) -> None: ...

    @abstractmethod
    async def delete(self, session_id: uuid.UUID) -> None: ...

    @abstractmethod
    async def request_stop(self, session_id: uuid.UUID) -> None: ...

    @abstractmethod
    async def clear_stop(self, session_id: uuid.UUID) -> None: ...

    @abstractmethod
    async def append_person(
        self,
        chat: Chat,
        message: str,
        context: dict[str, Any] | None,
        access_mode: AccessMode = AccessMode.NORMAL,
    ) -> int: ...

    @abstractmethod
    async def enqueue_wakeup(
        self, chat: Chat, message_seq: int, access_mode: AccessMode = AccessMode.NORMAL
    ) -> None: ...

    @abstractmethod
    async def continue_paused(self, session_id: uuid.UUID) -> bool: ...

    @abstractmethod
    async def parts_after(self, session_id: uuid.UUID, after: int, limit: int) -> list[Part]: ...
