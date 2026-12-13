from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from src.app.application.common.policies.access_policy import Permission, assert_can, can
from src.app.application.common.ports.event_bus import Signal
from src.app.domain.assistant.chat import (
    PAGE_DEFAULT,
    PAGE_MAX,
    PARTS_PAGE,
    NewChat,
    clean_text,
    clean_title,
    title_from,
)
from src.app.domain.assistant.destinations import validated_context
from src.app.domain.assistant.errors import (
    AssistantDisabledError,
    AssistantUnavailableError,
    ChatNotFoundError,
    SessionEndedError,
)
from src.app.domain.assistant.mode import NORMAL, ChatChoice
from src.app.domain.operators.operator import KEY_DISPLAY, new_assistant, new_key
from src.app.domain.users.entities.api_token import hash_secret
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator
    from decimal import Decimal

    from src.app.application.assistant.choice import ChoiceCheck
    from src.app.application.assistant.throttle import AssistantThrottle, StreamSlots
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.assistant_keys import AssistantKeys, AssistantSealer
    from src.app.application.common.ports.event_bus import EventBus
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.assistant.chat import Chat, ChatRepository, Part
    from src.app.domain.operators.operator import OperatorRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.value_objects import WorkspaceId

KEEPALIVE_SECONDS: Final = 15.0
POLL_SECONDS: Final = 5.0


@dataclass(frozen=True, slots=True)
class Allotment:
    usd: Decimal
    tokens: int


class _Chats:
    def __init__(
        self,
        chats: ChatRepository,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._chats = chats
        self._bus = bus
        self._throttle = throttle
        self._unit_of_work = unit_of_work

    async def _own(self, actor: Principal, session_id: uuid.UUID, *, lock: bool = False) -> Chat:
        chat = await self._chats.visible(session_id, actor.user_id.value, lock=lock)
        if chat is None or not can(actor, chat.workspace_id, Permission.VIEW):
            raise ChatNotFoundError
        return chat

    def _announce(self, session_id: uuid.UUID) -> None:
        async def publish() -> None:
            await self._bus.publish(Signal.ASSISTANT)
            await self._bus.publish(Signal.ASSISTANT_SESSION, key=str(session_id))

        self._unit_of_work.after_commit(publish)


class OpenChat(_Chats):
    def __init__(
        self,
        chats: ChatRepository,
        operators: OperatorRepository,
        activity: ActivityLog,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
        allotment: Allotment,
        keys: AssistantKeys,
        sealer: AssistantSealer,
        choices: ChoiceCheck,
    ) -> None:
        super().__init__(chats, bus, throttle, unit_of_work)
        self._choices = choices
        self._operators = operators
        self._activity = activity
        self._allotment = allotment
        self._keys = keys
        self._sealer = sealer

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        text: str,
        context: dict[str, Any] | None,
        choice: ChatChoice = NORMAL,
    ) -> Chat:
        assert_can(actor, workspace_id, Permission.VIEW)
        cleaned = clean_text(text)
        checked = validated_context(context)
        chosen = await self._choices.checked(workspace_id, choice)
        await self._throttle.check(actor.user_id.value)
        operator_id = await self._assistant(actor, workspace_id)
        created = NewChat(
            id=uuid.uuid7(),
            workspace_id=workspace_id,
            user_id=actor.user_id.value,
            operator_id=operator_id,
            title=title_from(cleaned),
            allotment_usd=self._allotment.usd,
            allotment_tokens=self._allotment.tokens,
        )
        await self._chats.add(created)
        chat = await self._own(actor, created.id)
        seq = await self._chats.append_person(chat, cleaned, checked, chosen)
        await self._chats.enqueue_wakeup(chat, seq, chosen)
        self._announce(chat.id)
        await self._unit_of_work.commit()
        return chat

    async def _assistant(self, actor: Principal, workspace_id: WorkspaceId) -> uuid.UUID:
        if await self._operators.assistant_off(workspace_id):
            raise AssistantDisabledError
        if not self._sealer.available:
            raise AssistantUnavailableError
        existing = await self._operators.live_assistant(workspace_id)
        if existing is not None and await self._keys.sealed_operator(workspace_id) == existing.id:
            return existing.id
        await self._operators.lock_workspace(workspace_id)
        if await self._operators.assistant_off(workspace_id):
            raise AssistantDisabledError
        existing = await self._operators.live_assistant(workspace_id)
        now = datetime.now(UTC)
        if existing is None:
            existing = new_assistant(workspace_id, now)
            await self._operators.add(existing)
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.ASSISTANT_CREATED,
                {"operator_id": str(existing.id)},
                now,
            )
        if await self._keys.sealed_operator(workspace_id) != existing.id:
            secret = new_key()
            await self._operators.add_key(existing.id, hash_secret(secret), secret[:KEY_DISPLAY])
            await self._keys.store(
                workspace_id, existing.id, self._sealer.seal(existing.id, secret)
            )
        return existing.id


class PostMessage(_Chats):
    def __init__(
        self,
        chats: ChatRepository,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
        choices: ChoiceCheck,
    ) -> None:
        super().__init__(chats, bus, throttle, unit_of_work)
        self._choices = choices

    async def execute(
        self,
        actor: Principal,
        session_id: uuid.UUID,
        text: str,
        context: dict[str, Any] | None,
        choice: ChatChoice = NORMAL,
    ) -> int:
        cleaned = clean_text(text)
        checked = validated_context(context)
        await self._throttle.check(actor.user_id.value)
        chat = await self._own(actor, session_id, lock=True)
        if chat.state == "ended":
            raise SessionEndedError
        chosen = await self._choices.checked(chat.workspace_id, choice)
        seq = await self._chats.append_person(chat, cleaned, checked, chosen)
        if chat.state == "paused":
            await self._chats.continue_paused(chat.id)
        await self._chats.clear_stop(chat.id)
        await self._chats.enqueue_wakeup(chat, seq, chosen)
        self._announce(chat.id)
        await self._unit_of_work.commit()
        return seq


class ManageChats(_Chats):
    async def list(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        limit: int | None,
        before: datetime | None,
    ) -> list[Chat]:
        assert_can(actor, workspace_id, Permission.VIEW)
        page = min(limit or PAGE_DEFAULT, PAGE_MAX)
        return await self._chats.list_for(workspace_id, actor.user_id.value, page, before)

    async def get(self, actor: Principal, session_id: uuid.UUID) -> Chat:
        return await self._own(actor, session_id)

    async def rename(self, actor: Principal, session_id: uuid.UUID, title: str) -> Chat:
        cleaned = clean_title(title)
        chat = await self._own(actor, session_id, lock=True)
        await self._chats.rename(chat.id, cleaned)
        await self._unit_of_work.commit()
        return await self._own(actor, session_id)

    async def delete(self, actor: Principal, session_id: uuid.UUID) -> None:
        chat = await self._own(actor, session_id, lock=True)
        await self._chats.delete(chat.id)
        await self._unit_of_work.commit()

    async def stop(self, actor: Principal, session_id: uuid.UUID) -> None:
        chat = await self._own(actor, session_id, lock=True)
        await self._chats.request_stop(chat.id)
        await self._unit_of_work.commit()


class ReadChat(_Chats):
    async def parts(
        self, actor: Principal, session_id: uuid.UUID, after: int, limit: int | None
    ) -> list[Part]:
        chat = await self._own(actor, session_id)
        parts = await self._chats.parts_after(chat.id, after, min(limit or PARTS_PAGE, PARTS_PAGE))
        await self._unit_of_work.rollback()
        return parts


class StreamChat(_Chats):
    def __init__(
        self,
        chats: ChatRepository,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
        slots: StreamSlots,
        *,
        stream_seconds: float,
    ) -> None:
        super().__init__(chats, bus, throttle, unit_of_work)
        self._slots = slots
        self._stream_seconds = stream_seconds

    async def open(
        self, actor: Principal, session_id: uuid.UUID, after: int
    ) -> AsyncGenerator[Part | None]:
        """Takes one of the person's stream slots (`429 too_many_streams` past the cap); the
        stream gives it back when it ends, however it ends."""
        await self._own(actor, session_id)
        await self._unit_of_work.rollback()
        user_id = actor.user_id.value
        counted = await self._slots.take(user_id)
        return self._follow(user_id, session_id, after, counted=counted)

    async def _follow(
        self, user_id: int, session_id: uuid.UUID, after: int, *, counted: bool
    ) -> AsyncGenerator[Part | None]:
        try:
            async for part in self._parts(user_id, session_id, after):
                yield part
        finally:
            if counted:
                await self._slots.give_back(user_id)

    async def _parts(
        self, user_id: int, session_id: uuid.UUID, after: int
    ) -> AsyncIterator[Part | None]:
        clock = asyncio.get_running_loop().time
        ends = clock() + self._stream_seconds
        last_sent = clock()
        cursor = after
        while True:
            parts = await self._read(user_id, session_id, cursor)
            if parts is None:
                return
            for part in parts:
                yield part
                cursor = part.seq
            if parts:
                last_sent = clock()
                if len(parts) >= PARTS_PAGE:
                    continue
            now = clock()
            if now >= ends:
                return
            if now - last_sent >= KEEPALIVE_SECONDS:
                yield None
                last_sent = now
            await self._bus.wait(
                [Signal.ASSISTANT_SESSION], min(POLL_SECONDS, ends - now), key=str(session_id)
            )

    async def _read(self, user_id: int, session_id: uuid.UUID, cursor: int) -> list[Part] | None:
        try:
            chat = await self._chats.visible(session_id, user_id)
            if chat is None:
                return None
            return await self._chats.parts_after(session_id, cursor, PARTS_PAGE)
        finally:
            await self._unit_of_work.rollback()
