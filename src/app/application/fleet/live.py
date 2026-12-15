"""Live metrics (`MACHINE_INSIGHT_PLAN` 11.1).

A page asks for live; the agent, woken by the jobs signal, posts a sample every two seconds while
the flag lives in Redis; samples cross processes through a Redis stream, never memory, and nothing
here touches Postgres while it waits.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from pydantic import ValidationError as PydanticValidationError

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.cache import Cache, CacheUnavailableError
from src.app.application.common.ports.event_bus import EventBus, Signal
from src.app.application.common.ports.live_samples import (
    LiveEntry,
    LiveLimitError,
    LiveSamples,
    LiveUnavailableError,
)
from src.app.application.fleet.use_cases import live_machine
from src.app.application.playbooks.services.pull_throttle import PullThrottle
from src.app.domain.fleet.errors import (
    InvalidLiveSampleError,
    LiveLimitReachedError,
    LiveSampleTooLargeError,
    MachineNotFoundError,
    TooManyLiveStreamsError,
)
from src.app.domain.fleet.errors import LiveUnavailableError as LiveUnavailableAppError
from src.app.domain.fleet.metrics import MetricsSample

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncGenerator

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.workspaces.machine_tokens import MachineTokenRepository

LIVE_WINDOW_SECONDS: Final = 300
WORKSPACE_LIMIT: Final = 20
DEPLOYMENT_LIMIT: Final = 100
STREAM_KEEP: Final = 150
MAX_SAMPLE_BYTES: Final = 4096
STREAM_SECONDS: Final = 300.0
STREAMS_PER_PERSON: Final = 4
KEEPALIVE_SECONDS: Final = 15.0
POLL_SECONDS: Final = 2.0
PAGE: Final = 100
_ENTRY_ID: Final = re.compile(r"^\d{1,16}-\d{1,16}$")
START: Final = "0-0"


class LiveRequestThrottle(PullThrottle):
    _key = "live:person"
    _message = "Too many live requests; wait a minute."


class LiveSampleThrottle(PullThrottle):
    _key = "live:sample"
    _message = "Samples come at most once a second."


class LiveSlots:
    def __init__(self, cache: Cache, *, limit: int, ttl_seconds: int) -> None:
        self._cache = cache
        self._limit = limit
        self._ttl = ttl_seconds

    async def take(self, user_id: int) -> bool:
        key = f"live-streams:{user_id}"
        try:
            count = await self._cache.adjust(key, 1, self._ttl)
        except CacheUnavailableError:
            return False
        if count > self._limit:
            await self.give_back(user_id)
            raise TooManyLiveStreamsError(self._limit)
        return True

    async def give_back(self, user_id: int) -> None:
        try:
            await self._cache.adjust(f"live-streams:{user_id}", -1, self._ttl)
        except CacheUnavailableError:
            return


def entry_id(raw: str | None) -> str:
    return raw if raw is not None and _ENTRY_ID.match(raw) else START


class StartLive:
    def __init__(
        self,
        machines: MachineRepository,
        samples: LiveSamples,
        bus: EventBus,
        throttle: LiveRequestThrottle,
    ) -> None:
        self._machines = machines
        self._samples = samples
        self._bus = bus
        self._throttle = throttle

    async def execute(self, actor: Principal, machine_id: uuid.UUID) -> datetime:
        found = await self._machines.get(machine_id)
        if found is None or found.machine.revoked_at is not None:
            raise MachineNotFoundError
        workspace_id = found.machine.workspace_id
        assert_can(actor, workspace_id, Permission.VIEW)
        await self._throttle.check(client_ip=str(actor.user_id.value))
        try:
            until = await self._samples.request(
                workspace_id,
                machine_id,
                datetime.now(UTC),
                window_seconds=LIVE_WINDOW_SECONDS,
                workspace_limit=WORKSPACE_LIMIT,
                deployment_limit=DEPLOYMENT_LIMIT,
            )
        except LiveLimitError as exc:
            raise LiveLimitReachedError(
                "in this workspace" if exc.scope == "workspace" else "on this deployment"
            ) from exc
        except LiveUnavailableError as exc:
            raise LiveUnavailableAppError from exc
        await self._bus.publish(Signal.JOBS, key=str(machine_id))
        return until


class AcceptLiveSample:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        samples: LiveSamples,
        bus: EventBus,
        throttle: LiveSampleThrottle,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._tokens = tokens
        self._samples = samples
        self._bus = bus
        self._throttle = throttle
        self._unit_of_work = unit_of_work

    async def execute(self, bearer: str | None, metrics: dict[str, Any]) -> datetime | None:
        machine = await live_machine(self._machines, self._tokens, bearer)
        await self._unit_of_work.rollback()
        now = datetime.now(UTC)
        until = await self._samples.until(machine.id, now)
        if until is None:
            return None
        await self._throttle.check(client_ip=str(machine.id))
        try:
            sample = MetricsSample.model_validate(metrics)
        except PydanticValidationError as exc:
            raise InvalidLiveSampleError from exc
        body = sample.model_dump_json(exclude_defaults=False)
        envelope = f'{{"at":"{now.isoformat()}","metrics":{body}}}'
        if len(envelope.encode()) > MAX_SAMPLE_BYTES:
            raise LiveSampleTooLargeError
        try:
            await self._samples.publish(machine.id, envelope, keep=STREAM_KEEP)
        except LiveUnavailableError:
            return until
        await self._bus.publish(Signal.MACHINE_LIVE, key=str(machine.id))
        return until


class StreamLive:
    def __init__(
        self,
        machines: MachineRepository,
        samples: LiveSamples,
        bus: EventBus,
        slots: LiveSlots,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._samples = samples
        self._bus = bus
        self._slots = slots
        self._unit_of_work = unit_of_work

    async def open(
        self, actor: Principal, machine_id: uuid.UUID, after: str
    ) -> AsyncGenerator[LiveEntry | None]:
        found = await self._machines.get(machine_id)
        if found is None or found.machine.revoked_at is not None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        await self._unit_of_work.rollback()
        user_id = actor.user_id.value
        counted = await self._slots.take(user_id)
        return self._follow(user_id, machine_id, after, counted=counted)

    async def _follow(
        self, user_id: int, machine_id: uuid.UUID, after: str, *, counted: bool
    ) -> AsyncGenerator[LiveEntry | None]:
        clock = asyncio.get_running_loop().time
        ends = clock() + STREAM_SECONDS
        last_sent = clock()
        cursor = after
        try:
            while True:
                try:
                    entries = await self._samples.read(machine_id, cursor, PAGE)
                except LiveUnavailableError:
                    return
                for entry in entries:
                    yield entry
                    cursor = entry.id
                if entries:
                    last_sent = clock()
                    if len(entries) >= PAGE:
                        continue
                now = clock()
                if now >= ends:
                    return
                if now - last_sent >= KEEPALIVE_SECONDS:
                    yield None
                    last_sent = now
                await self._bus.wait(
                    [Signal.MACHINE_LIVE], min(POLL_SECONDS, ends - now), key=str(machine_id)
                )
        finally:
            if counted:
                await self._slots.give_back(user_id)
