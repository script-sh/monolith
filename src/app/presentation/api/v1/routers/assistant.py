import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import ClientDisconnect

from src.app.application.assistant.chats import (
    ManageChats,
    OpenChat,
    PostMessage,
    ReadChat,
    StreamChat,
)
from src.app.application.assistant.throttle import DictationLocks
from src.app.application.assistant.transcribe import TranscribeAudio
from src.app.core.config.settings import Settings
from src.app.domain.ai.chat_models import MAX_CHAT_MODEL_ID, PLATFORM, Effort, ModelRef
from src.app.domain.assistant.audio import MAX_AUDIO_BYTES
from src.app.domain.assistant.chat import MAX_TEXT, MAX_TITLE, PAGE_MAX, PARTS_PAGE, Chat, Part
from src.app.domain.assistant.errors import (
    AudioTooLargeError,
    AudioUploadTimeoutError,
    InvalidAudioFormError,
)
from src.app.domain.assistant.mode import ChatChoice, ChatMode
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.dependencies.dictation import DictationSlots
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    THROTTLED,
)

router = APIRouter(tags=["assistant"], route_class=DishkaRoute, responses=COMMON_ERRORS)

_Text = Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]
_STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class ContextRequest(BaseModel):
    destination: str
    params: dict[str, str] = {}


_Target = Literal["ubuntu", "debian", "alpine"]


class ProviderModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: UUID
    id: Annotated[str, Field(min_length=1, max_length=MAX_CHAT_MODEL_ID)]

    def ref(self) -> ModelRef:
        return ModelRef(self.provider_id, self.id)


class PlatformModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: Literal[True]

    def ref(self) -> ModelRef:
        return PLATFORM


class MessageRequest(BaseModel):
    text: _Text
    context: ContextRequest | None = None
    mode: ChatMode = ChatMode.NORMAL
    targets: Annotated[list[_Target] | None, Field(min_length=1, max_length=3)] = None
    model: ProviderModelChoice | PlatformModelChoice | None = None
    effort: Effort | None = None

    @field_validator("targets")
    @classmethod
    def _unique(cls, targets: list[_Target] | None) -> list[_Target] | None:
        if targets is not None and len(set(targets)) != len(targets):
            raise ValueError("targets must be unique")
        return targets

    def choice(self) -> ChatChoice:
        return ChatChoice(
            self.mode,
            None if self.targets is None else tuple(self.targets),
            None if self.model is None else self.model.ref(),
            self.effort,
        )


class RenameRequest(BaseModel):
    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE)]


class SessionResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    title: str
    state: Literal["active", "paused", "ended"]
    pause_reason: str | None
    spent_usd: Decimal
    created_at: datetime
    last_activity_at: datetime


class SessionPageResponse(BaseModel):
    items: list[SessionResponse]


class PostedResponse(BaseModel):
    seq: int


class PartResponse(BaseModel):
    seq: int
    turn_id: UUID | None
    role: Literal["person", "assistant"]
    agent: str | None
    kind: str
    body: dict[str, Any]
    created_at: datetime
    answers_seq: int | None


class PartPageResponse(BaseModel):
    items: list[PartResponse]


def _session(chat: Chat) -> SessionResponse:
    return SessionResponse(
        id=chat.id,
        workspace_id=chat.workspace_id.value,
        title=chat.title,
        state=chat.state,
        pause_reason=chat.pause_reason,
        spent_usd=chat.spent_usd,
        created_at=chat.created_at,
        last_activity_at=chat.last_activity_at,
    )


def _part(part: Part) -> PartResponse:
    return PartResponse(
        seq=part.seq,
        turn_id=part.turn_id,
        role=part.role,
        agent=part.agent,
        kind=part.kind,
        body=part.body,
        created_at=part.created_at,
        answers_seq=part.answers_seq,
    )


def _context(request: MessageRequest) -> dict[str, Any] | None:
    return None if request.context is None else request.context.model_dump()


@router.post(
    "/workspaces/{workspace_id}/assistant/sessions",
    status_code=status.HTTP_201_CREATED,
    responses=FORBIDDEN | CONFLICTS | THROTTLED,
    summary="Start a chat with its first message",
)
async def create_session(
    workspace_id: UUID,
    payload: MessageRequest,
    actor: CurrentPrincipal,
    open_chat: FromDishka[OpenChat],
) -> SessionResponse:
    """The title is the message cut at a word boundary; no model is called for it."""
    chat = await open_chat.execute(
        actor, WorkspaceId(workspace_id), payload.text, _context(payload), payload.choice()
    )
    return _session(chat)


@router.get(
    "/workspaces/{workspace_id}/assistant/sessions",
    responses=FORBIDDEN,
    summary="The caller's own chats in a workspace, newest activity first",
)
async def list_sessions(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    chats: FromDishka[ManageChats],
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = 30,
    before: Annotated[datetime | None, Query()] = None,
) -> SessionPageResponse:
    """`before` is the last item's `last_activity_at`."""
    listed = await chats.list(actor, WorkspaceId(workspace_id), limit, before)
    return SessionPageResponse(items=[_session(chat) for chat in listed])


@router.get(
    "/assistant/sessions/{session_id}",
    responses=MAY_BE_MISSING,
    summary="One of the caller's own chats",
)
async def get_session(
    session_id: UUID, actor: CurrentPrincipal, chats: FromDishka[ManageChats]
) -> SessionResponse:
    return _session(await chats.get(actor, session_id))


@router.patch(
    "/assistant/sessions/{session_id}",
    responses=MAY_BE_MISSING,
    summary="Rename a chat",
)
async def rename_session(
    session_id: UUID,
    payload: RenameRequest,
    actor: CurrentPrincipal,
    chats: FromDishka[ManageChats],
) -> SessionResponse:
    return _session(await chats.rename(actor, session_id, payload.title))


@router.delete(
    "/assistant/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=MAY_BE_MISSING,
    summary="Delete a chat; the audit trail of its tool calls stays",
)
async def delete_session(
    session_id: UUID, actor: CurrentPrincipal, chats: FromDishka[ManageChats]
) -> Response:
    await chats.delete(actor, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/assistant/sessions/{session_id}/messages",
    status_code=status.HTTP_202_ACCEPTED,
    responses=MAY_BE_MISSING | CONFLICTS | THROTTLED,
    summary="Send a message; a paused chat continues with a fresh allotment",
)
async def post_message(
    session_id: UUID,
    payload: MessageRequest,
    actor: CurrentPrincipal,
    post: FromDishka[PostMessage],
) -> PostedResponse:
    return PostedResponse(
        seq=await post.execute(actor, session_id, payload.text, _context(payload), payload.choice())
    )


@router.get(
    "/assistant/sessions/{session_id}/messages",
    responses=MAY_BE_MISSING,
    summary="A chat's parts after a cursor, in order",
)
async def list_messages(
    session_id: UUID,
    actor: CurrentPrincipal,
    read: FromDishka[ReadChat],
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=PARTS_PAGE)] = PARTS_PAGE,
) -> PartPageResponse:
    return PartPageResponse(
        items=[_part(part) for part in await read.parts(actor, session_id, after, limit)]
    )


def _frame(part: Part | None) -> str:
    if part is None:
        return ": keepalive\n\n"
    return f"id: {part.seq}\nevent: part\ndata: {_part(part).model_dump_json()}\n\n"


@router.get(
    "/assistant/sessions/{session_id}/stream",
    responses=MAY_BE_MISSING
    | {200: {"description": "Server-sent events.", "content": {"text/event-stream": {}}}},
    summary="Follow a chat's parts live (server-sent events)",
)
async def stream_session(
    session_id: UUID,
    actor: CurrentPrincipal,
    stream: FromDishka[StreamChat],
    after: Annotated[int | None, Query(ge=0)] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Each event is `id: <seq>`, `event: part`, `data: <Part>`; a comment every 15 s; the
    stream closes after 5 minutes. `Last-Event-ID`, when a number, wins over `after`. A person
    holds at most `ASSISTANT_STREAMS_PER_PERSON` (6) open streams; one more is
    `429 too_many_streams`."""
    cursor = after or 0
    if last_event_id is not None and last_event_id.isdecimal():
        cursor = int(last_event_id)
    parts = await stream.open(actor, session_id, cursor)

    async def frames() -> AsyncIterator[str]:
        async with aclosing(parts):
            async for part in parts:
                yield _frame(part)

    return StreamingResponse(frames(), media_type="text/event-stream", headers=_STREAM_HEADERS)


@router.post(
    "/assistant/sessions/{session_id}/stop",
    status_code=status.HTTP_202_ACCEPTED,
    responses=MAY_BE_MISSING,
    summary="Stop the running turn; the next message releases it",
)
async def stop_session(
    session_id: UUID, actor: CurrentPrincipal, chats: FromDishka[ManageChats]
) -> Response:
    await chats.stop(actor, session_id)
    return Response(status_code=status.HTTP_202_ACCEPTED)


class TranscriptionResponse(BaseModel):
    text: str = Field(max_length=MAX_TEXT)
    seconds: int = Field(ge=1)


_AUDIO_FORM = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["audio"],
                    "properties": {"audio": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}
_FORM_PREFIX = b"multipart/form-data"


class _AudioForm:
    def __init__(self) -> None:
        self.audio = bytearray()
        self.headers: dict[bytes, bytes] = {}
        self.field = b""
        self.parts = 0
        self.ended = False

    def part_begin(self) -> None:
        self.parts += 1
        if self.parts > 1:
            raise InvalidAudioFormError
        self.headers.clear()

    def header_field(self, data: bytes, start: int, end: int) -> None:
        self.field += data[start:end]

    def header_value(self, data: bytes, start: int, end: int) -> None:
        name = self.field.lower()
        self.headers[name] = self.headers.get(name, b"") + data[start:end]

    def header_end(self) -> None:
        self.field = b""

    def headers_finished(self) -> None:
        _, params = parse_options_header(self.headers.get(b"content-disposition", b""))
        if params.get(b"name") != b"audio" or not self.headers.get(b"content-type"):
            raise InvalidAudioFormError

    def part_data(self, data: bytes, start: int, end: int) -> None:
        if len(self.audio) + end - start > MAX_AUDIO_BYTES:
            raise AudioTooLargeError
        self.audio.extend(data[start:end])

    def end(self) -> None:
        self.ended = True


UPLOAD_GRACE_SECONDS: Final = 3.0
MIN_UPLOAD_BYTES_PER_SECOND: Final = 16 * 1024


async def _chunks(request: Request) -> AsyncIterator[bytes]:
    """The body, cut off once it falls behind 16 KiB/s after the first 3 s (B5 F7): a trickle
    cannot hold the person's dictation for the whole upload window."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    received = 0
    stream = request.stream().__aiter__()
    while True:
        due = started + max(UPLOAD_GRACE_SECONDS, (received + 1) / MIN_UPLOAD_BYTES_PER_SECOND)
        try:
            async with asyncio.timeout_at(due):
                chunk = await anext(stream)
        except StopAsyncIteration:
            return
        except TimeoutError:
            raise AudioUploadTimeoutError from None
        received += len(chunk)
        yield chunk


async def _read_audio(request: Request) -> tuple[str, bytes]:
    kind, options = parse_options_header(request.headers.get("content-type", ""))
    boundary = options.get(b"boundary")
    if kind != _FORM_PREFIX or not boundary:
        raise InvalidAudioFormError
    form = _AudioForm()
    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": form.part_begin,
            "on_header_field": form.header_field,
            "on_header_value": form.header_value,
            "on_header_end": form.header_end,
            "on_headers_finished": form.headers_finished,
            "on_part_data": form.part_data,
            "on_end": form.end,
        },
    )
    try:
        async for chunk in _chunks(request):
            parser.write(chunk)
        parser.finalize()
    except MultipartParseError, ClientDisconnect:
        raise InvalidAudioFormError from None
    if not form.ended or form.parts != 1:
        raise InvalidAudioFormError
    return form.headers[b"content-type"].decode("latin-1"), bytes(form.audio)


@router.post(
    "/assistant/transcribe",
    responses=FORBIDDEN | CONFLICTS | THROTTLED,
    summary="Turn a short recording into text for the composer",
    openapi_extra=_AUDIO_FORM,
)
async def transcribe(
    request: Request,
    workspace_id: Annotated[UUID, Query()],
    actor: CurrentPrincipal,
    use_case: FromDishka[TranscribeAudio],
    slots: FromDishka[DictationSlots],
    locks: FromDishka[DictationLocks],
    settings: FromDishka[Settings],
) -> TranscriptionResponse:
    """One `audio` part (WebM/Opus, at most 10 MiB and 2 minutes). Answers the text only; nothing
    is stored and nothing is sent as a message. The workspace's `transcribe` model is metered
    against its budget by the length measured on the server."""
    admission = await use_case.admit(actor, WorkspaceId(workspace_id))
    async with locks.hold(admission.user_id):
        try:
            async with asyncio.timeout(settings.assistant.dictation_upload_seconds):
                content_type, data = await _read_audio(request)
        except TimeoutError:
            raise AudioUploadTimeoutError from None
        async with slots.take():
            done = await use_case.complete(admission, content_type, data)
    return TranscriptionResponse(text=done.text, seconds=done.seconds)
