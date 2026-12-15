"""Live metrics: a page asks, the agent answers every two seconds, a stream carries it back
(`MACHINE_INSIGHT_PLAN` 11.1)."""

from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.app.application.common.ports.live_samples import LiveEntry
from src.app.application.fleet.live import AcceptLiveSample, StartLive, StreamLive, entry_id
from src.app.domain.fleet.metrics import LIVE_INTERVAL_SECONDS
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
    THROTTLED,
)
from src.app.presentation.api.v1.routers.jobs import _bearer

router = APIRouter(tags=["live"], route_class=DishkaRoute, responses=COMMON_ERRORS)

_STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class LiveResponse(BaseModel):
    live_until: datetime
    interval_seconds: int = LIVE_INTERVAL_SECONDS


class AgentLiveRequest(BaseModel):
    metrics: dict[str, Any]


class AgentLiveResponse(BaseModel):
    live_until: datetime | None
    interval_seconds: int | None


@router.post(
    "/machines/{machine_id}/live",
    responses=FORBIDDEN | MAY_BE_MISSING | THROTTLED,
    summary="Ask a machine for live metrics for the next five minutes",
    description=(
        "Viewer. The page repeats this every 60 s while it is visible. The machine's agent is "
        "woken at once and posts a sample every 2 s until `live_until`. At most 20 machines per "
        "workspace and 100 per deployment are live; `429 live_limit_reached` past that, "
        "`429` after 10 requests a minute."
    ),
)
async def start_live(
    machine_id: UUID, actor: CurrentPrincipal, start: FromDishka[StartLive]
) -> LiveResponse:
    return LiveResponse(live_until=await start.execute(actor, machine_id))


@router.post(
    "/agent/live",
    responses=REQUIRES_TOKEN | THROTTLED,
    summary="Post one live sample",
    description=(
        "Machine credential. Answers `live_until: null` when nobody is watching any more; the "
        "agent then stops. A sample is at most 4 KiB; nothing is stored in the database."
    ),
)
async def agent_live(
    request: Request, payload: AgentLiveRequest, accept: FromDishka[AcceptLiveSample]
) -> AgentLiveResponse:
    until = await accept.execute(_bearer(request), payload.metrics)
    return AgentLiveResponse(
        live_until=until, interval_seconds=LIVE_INTERVAL_SECONDS if until is not None else None
    )


def _frame(entry: LiveEntry | None) -> str:
    if entry is None:
        return ": keepalive\n\n"
    return f"id: {entry.id}\nevent: sample\ndata: {entry.sample}\n\n"


@router.get(
    "/machines/{machine_id}/live/stream",
    responses=FORBIDDEN
    | MAY_BE_MISSING
    | THROTTLED
    | {200: {"description": "Server-sent events.", "content": {"text/event-stream": {}}}},
    summary="Follow a machine's live samples (server-sent events)",
)
async def stream_live(
    machine_id: UUID,
    actor: CurrentPrincipal,
    stream: FromDishka[StreamLive],
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Each event is `id: <stream id>`, `event: sample`, `data: {"at", "metrics"}`; a comment
    every 15 s; the stream closes after 5 minutes, and `Last-Event-ID` resumes it. Without it the
    stream starts with what is kept (about the last five minutes). A person holds at most 4."""
    entries = await stream.open(actor, machine_id, entry_id(last_event_id))

    async def frames() -> AsyncIterator[str]:
        async with aclosing(entries):
            async for entry in entries:
                yield _frame(entry)

    return StreamingResponse(frames(), media_type="text/event-stream", headers=_STREAM_HEADERS)
