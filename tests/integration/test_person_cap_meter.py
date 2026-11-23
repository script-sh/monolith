from __future__ import annotations

import secrets
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from redis.asyncio import Redis

from src.app.application.ai.errors import AllowanceUnavailableError, PersonLimitReachedError
from src.app.application.common.ports.ai_models import Caller, Route, RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderKind
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.ai.meter import CallMeter
from src.app.infrastructure.ai.usage import TokenUsage
from src.app.infrastructure.cache.redis_ai_allowance import RedisAiAllowance
from tests.ai_doubles import RecordingLedger
from tests.integration.test_ai_allowance_store import LIMIT, redis

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_allowance import AiAllowance

pytestmark = pytest.mark.integration
__all__ = ["redis"]

CAP = Decimal("0.05")
CALL = Decimal("0.03")


def own_route(workspace: WorkspaceId, cap: Decimal | None = CAP) -> Route:
    return Route(
        source=RouteSource.WORKSPACE,
        workspace_id=workspace,
        purpose=Purpose.AGENT,
        kind=ProviderKind.OPENROUTER,
        model="m",
        max_output_tokens=100,
        identity="openrouter:m@x",
        provider_id=uuid.uuid4(),
        person_daily_usd=cap,
    )


async def spend(allowance: AiAllowance, route: Route, user: int) -> None:
    meter = CallMeter(RecordingLedger(), route, Caller(user_id=user), None, allowance)
    flight = await meter.open(10, None)
    await meter.succeeded(flight, TokenUsage(), CALL, False)


async def test_a_viewer_on_the_workspace_key_stops_at_the_cap_and_others_do_not(
    redis: Redis,
) -> None:
    allowance = RedisAiAllowance(redis, LIMIT)
    workspace = WorkspaceId(uuid.uuid4())
    viewer, colleague = (secrets.randbelow(10**9) + 1 for _ in range(2))

    for _ in range(2):
        await spend(allowance, own_route(workspace), viewer)
    with pytest.raises(PersonLimitReachedError):
        await spend(allowance, own_route(workspace), viewer)
    await spend(allowance, own_route(workspace), colleague)
    await spend(allowance, own_route(WorkspaceId(uuid.uuid4())), viewer)
    for _ in range(5):
        await spend(allowance, own_route(workspace, None), viewer)

    assert await allowance.spent_person(workspace.value, viewer) == CALL * 2
    assert await allowance.spent(viewer) == Decimal(0)


async def test_the_cap_fails_closed_when_its_store_cannot_answer() -> None:
    dead: Redis = Redis(host="127.0.0.1", port=1, decode_responses=True)
    ledger = RecordingLedger()
    meter = CallMeter(
        ledger,
        own_route(WorkspaceId(uuid.uuid4())),
        Caller(user_id=1),
        None,
        RedisAiAllowance(dead, LIMIT),
    )

    with pytest.raises(AllowanceUnavailableError):
        await meter.open(10, None)

    assert ledger.reserved == []
    await dead.aclose()
