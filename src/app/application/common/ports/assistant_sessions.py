from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.assistant.mode import ChatMode

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from src.app.domain.ai.chat_models import Effort, ModelRef
    from src.app.domain.workspaces.value_objects import Role, WorkspaceId


@dataclass(frozen=True, slots=True)
class LiveSession:
    session_id: uuid.UUID
    workspace_id: WorkspaceId
    operator_id: uuid.UUID
    user_id: int
    role: Role
    state: str
    stop_requested: bool
    over_allotment: bool
    lease_token: uuid.UUID | None = None
    turn_started_at: datetime | None = None
    mode: ChatMode = ChatMode.NORMAL
    message_seq: int | None = None
    choice_lost: bool = False
    model: ModelRef | None = None
    effort: Effort | None = None


class AssistantSessions(ABC):
    @abstractmethod
    async def live(
        self, session_id: uuid.UUID, lease_token: uuid.UUID | None = None
    ) -> LiveSession | None:
        """With a lease token, None unless that token holds a running, unexpired wake-up of
        the chat; `turn_started_at` is then when that wake-up was queued."""

    @abstractmethod
    async def refusals(self, operator_id: uuid.UUID, code: str, limit: int) -> dict[uuid.UUID, int]:
        """Per chat of the operator, how many local refusals with `code` its turns wrote, the
        chats with most first."""

    @abstractmethod
    async def pause(self, session_id: uuid.UUID, reason: str) -> bool: ...

    @abstractmethod
    async def end_all(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def forget_key(self, workspace_id: WorkspaceId) -> None: ...
