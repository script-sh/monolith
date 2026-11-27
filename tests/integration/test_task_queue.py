from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, ClassVar

import pytest
from dishka import Provider, Scope, from_context, make_async_container, provide
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.common.ports.event_bus import EventBus, Signal
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.signals import CommitSignals
from src.app.application.common.tasks import Registration, TaskPolicy, TaskRegistry
from src.app.infrastructure.messaging.memory_event_bus import MemoryEventBus
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from src.app.infrastructure.queue.sqlalchemy_task_queue import SqlAlchemyTaskQueue
from src.app.infrastructure.queue.task_store import SqlAlchemyTaskStore
from src.app.worker.runner import Worker, WorkerConfig

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Collection

    from dishka import AsyncContainer
    from sqlalchemy import Engine
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

INSTANT = (timedelta(0),)


class Succeeds(Task):
    kind: ClassVar[str] = "test.succeeds"
    n: int = 0


class Fails(Task):
    kind: ClassVar[str] = "test.fails"


class Refuses(Task):
    kind: ClassVar[str] = "test.refuses"


class Sleeps(Task):
    kind: ClassVar[str] = "test.sleeps"


@dataclass
class CallLog:
    calls: list[str] = field(default_factory=list)
    started: asyncio.Event = field(default_factory=asyncio.Event)


class SucceedsHandler:
    def __init__(self, log: CallLog) -> None:
        self._log = log

    async def handle(self, task: Task) -> None:
        self._log.calls.append(task.kind)


class FailsHandler(SucceedsHandler):
    async def handle(self, task: Task) -> None:
        await super().handle(task)
        raise RuntimeError("always")


class RefusesHandler(SucceedsHandler):
    async def handle(self, task: Task) -> None:
        await super().handle(task)
        raise PermanentTaskError("never")


class SleepsHandler(SucceedsHandler):
    async def handle(self, task: Task) -> None:
        self._log.started.set()
        await asyncio.sleep(60)


class Handlers(Provider):
    log = from_context(provides=CallLog, scope=Scope.APP)

    @provide(scope=Scope.REQUEST)
    def succeeds(self, log: CallLog) -> SucceedsHandler:
        return SucceedsHandler(log)

    @provide(scope=Scope.REQUEST)
    def fails(self, log: CallLog) -> FailsHandler:
        return FailsHandler(log)

    @provide(scope=Scope.REQUEST)
    def refuses(self, log: CallLog) -> RefusesHandler:
        return RefusesHandler(log)

    @provide(scope=Scope.REQUEST)
    def sleeps(self, log: CallLog) -> SleepsHandler:
        return SleepsHandler(log)


REGISTRY = TaskRegistry(
    [
        Registration(Succeeds, SucceedsHandler),
        Registration(Fails, FailsHandler, TaskPolicy(max_attempts=3, waits=INSTANT)),
        Registration(Refuses, RefusesHandler, TaskPolicy(waits=INSTANT)),
        Registration(Sleeps, SleepsHandler),
    ]
)


class DroppingBus(EventBus):
    async def publish(self, signal: Signal, key: str | None = None) -> None:
        return None

    async def wait(
        self, signals: Collection[Signal], timeout: float, key: str | None = None
    ) -> bool:
        await asyncio.sleep(timeout)
        return False


class QuietWorker(Worker):
    async def deliver_notifications(self) -> None:
        return None

    async def reap_jobs(self) -> int:
        return 0


@pytest.fixture
async def factory(
    migrated_url: str, engine: Engine
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE tasks"))
    async_engine = create_async_engine(migrated_url)
    try:
        yield async_sessionmaker(async_engine, expire_on_commit=False)
    finally:
        await async_engine.dispose()


@pytest.fixture
def log() -> CallLog:
    return CallLog()


@pytest.fixture
async def container(log: CallLog) -> AsyncIterator[AsyncContainer]:
    built = make_async_container(Handlers(), context={CallLog: log})
    try:
        yield built
    finally:
        await built.close()


def worker(
    container: AsyncContainer,
    factory: async_sessionmaker[AsyncSession],
    *,
    bus: EventBus | None = None,
    registry: TaskRegistry = REGISTRY,
    config: WorkerConfig | None = None,
) -> Worker:
    return QuietWorker(
        container,
        SqlAlchemyTaskStore(factory),
        bus or MemoryEventBus(),
        registry,
        config or WorkerConfig(),
    )


async def enqueue(
    factory: async_sessionmaker[AsyncSession],
    task: Task,
    *,
    bus: EventBus | None = None,
    dedupe_key: str | None = None,
    commit: bool = True,
) -> None:
    async with factory() as session:
        unit_of_work = SqlAlchemyUnitOfWork(session)
        queue = SqlAlchemyTaskQueue(session, CommitSignals(unit_of_work, bus or MemoryEventBus()))
        await queue.enqueue(task, dedupe_key=dedupe_key)
        if commit:
            await unit_of_work.commit()
        else:
            await unit_of_work.rollback()


async def rows(factory: async_sessionmaker[AsyncSession]) -> list[tuple[str, str, int]]:
    async with factory() as session:
        result = await session.execute(
            text("SELECT kind, state, attempts FROM tasks ORDER BY created_at, id")
        )
        return [(row.kind, row.state, row.attempts) for row in result]


async def execute(factory: async_sessionmaker[AsyncSession], statement: str) -> None:
    async with factory() as session, session.begin():
        await session.execute(text(statement))


async def test_a_rolled_back_enqueue_is_never_claimed_nor_signalled(
    factory: async_sessionmaker[AsyncSession], container: AsyncContainer, log: CallLog
) -> None:
    bus = MemoryEventBus()

    await enqueue(factory, Succeeds(), bus=bus, commit=False)

    assert await rows(factory) == []
    assert await bus.wait({Signal.TASKS}, 0.05) is False
    assert await worker(container, factory).drain() == 0
    assert log.calls == []


async def test_after_commit_sees_the_committed_row_and_a_failing_callback_spoils_nothing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    seen: list[list[tuple[str, str, int]]] = []

    async def observe() -> None:
        seen.append(await rows(factory))

    async def explode() -> None:
        raise RuntimeError("callback")

    async with factory() as session:
        unit_of_work = SqlAlchemyUnitOfWork(session)
        queue = SqlAlchemyTaskQueue(session, CommitSignals(unit_of_work, MemoryEventBus()))
        await queue.enqueue(Succeeds())
        unit_of_work.after_commit(explode)
        unit_of_work.after_commit(observe)
        await unit_of_work.commit()

    assert seen == [[("test.succeeds", "queued", 0)]]
    assert await rows(factory) == [("test.succeeds", "queued", 0)]


async def test_two_concurrent_claims_split_one_task_to_exactly_one(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await enqueue(factory, Succeeds())
    store = SqlAlchemyTaskStore(factory)

    first, second = await asyncio.gather(
        store.claim(Succeeds.kind, 5, timedelta(seconds=60)),
        store.claim(Succeeds.kind, 5, timedelta(seconds=60)),
    )

    assert sorted([len(first), len(second)]) == [0, 1]


async def test_a_worker_that_lost_its_lease_cannot_settle_the_task(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await enqueue(factory, Fails())
    store = SqlAlchemyTaskStore(factory)
    lease = timedelta(seconds=60)
    (stale,) = await store.claim(Fails.kind, 1, lease)
    await execute(factory, "UPDATE tasks SET lease_until = now() - interval '1 second'")
    await store.reap(REGISTRY.leasing(), TaskPolicy(waits=INSTANT).leasing)
    (current,) = await store.claim(Fails.kind, 1, lease)

    assert await store.finish(stale) is False
    assert await store.fail(stale, "late", None) is False
    assert await store.extend(stale, lease) is False
    assert await store.finish(current) is True
    assert await rows(factory) == [("test.fails", "done", 2)]


async def test_a_failing_task_is_tried_exactly_its_attempts_then_dies(
    factory: async_sessionmaker[AsyncSession], container: AsyncContainer, log: CallLog
) -> None:
    await enqueue(factory, Fails())
    await enqueue(factory, Refuses())

    await worker(container, factory).drain()

    assert log.calls.count(Fails.kind) == 3
    assert log.calls.count(Refuses.kind) == 1
    assert sorted(await rows(factory)) == [("test.fails", "dead", 3), ("test.refuses", "dead", 1)]


async def test_a_retry_waits_by_the_database_clock(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await enqueue(factory, Succeeds())
    store = SqlAlchemyTaskStore(factory)
    (claimed,) = await store.claim(Succeeds.kind, 1, timedelta(seconds=60))

    await store.fail(claimed, "transient", timedelta(minutes=5))

    async with factory() as session:
        wait = await session.scalar(text("SELECT run_at - now() FROM tasks"))
    assert wait is not None
    assert timedelta(minutes=4, seconds=55) < wait <= timedelta(minutes=5)
    assert await store.claim(Succeeds.kind, 1, timedelta(seconds=60)) == ()


async def test_an_expired_lease_is_reaped_only_once_past_and_dies_on_the_last_attempt(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await enqueue(factory, Fails())
    store = SqlAlchemyTaskStore(factory)
    policies = REGISTRY.leasing()
    default = TaskPolicy().leasing
    await store.claim(Fails.kind, 1, timedelta(seconds=60))

    await execute(factory, "UPDATE tasks SET lease_until = now() + interval '2 seconds'")
    assert await store.reap(policies, default) == 0
    await execute(factory, "UPDATE tasks SET lease_until = now() - interval '1 millisecond'")
    assert await store.reap(policies, default) == 1
    assert await rows(factory) == [("test.fails", "queued", 1)]

    await execute(
        factory,
        "UPDATE tasks SET state = 'running', attempts = 3, lease_token = gen_random_uuid(), "
        "lease_until = now() - interval '1 second'",
    )
    await store.reap(policies, default)

    assert await rows(factory) == [("test.fails", "dead", 3)]


async def test_a_dedupe_key_merges_queued_tasks_but_not_one_already_running(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await enqueue(factory, Succeeds(n=1), dedupe_key="same")
    await enqueue(factory, Succeeds(n=2), dedupe_key="same")
    assert len(await rows(factory)) == 1

    await SqlAlchemyTaskStore(factory).claim(Succeeds.kind, 1, timedelta(seconds=60))
    await enqueue(factory, Succeeds(n=3), dedupe_key="same")

    assert sorted(state for _, state, _ in await rows(factory)) == ["queued", "running"]


async def test_a_worker_never_claims_a_kind_it_has_no_handler_for(
    factory: async_sessionmaker[AsyncSession], container: AsyncContainer
) -> None:
    await enqueue(factory, Fails())
    older = TaskRegistry([Registration(Succeeds, SucceedsHandler)])

    assert await worker(container, factory, registry=older).drain() == 0
    assert await rows(factory) == [("test.fails", "queued", 0)]


async def test_shutdown_returns_an_unfinished_task_without_spending_its_attempt(
    factory: async_sessionmaker[AsyncSession], container: AsyncContainer, log: CallLog
) -> None:
    await enqueue(factory, Sleeps())
    stop = asyncio.Event()
    running = asyncio.create_task(
        worker(container, factory, config=WorkerConfig(shutdown_seconds=0.1)).run(stop)
    )

    await asyncio.wait_for(log.started.wait(), timeout=10)
    stop.set()
    await asyncio.wait_for(running, timeout=10)

    assert await rows(factory) == [("test.sleeps", "queued", 0)]


class CountingWorker(QuietWorker):
    deliveries = 0

    async def deliver_notifications(self) -> None:
        CountingWorker.deliveries += 1


async def test_without_any_signal_tasks_and_notifications_still_run_on_the_poll(
    factory: async_sessionmaker[AsyncSession], container: AsyncContainer, log: CallLog
) -> None:
    CountingWorker.deliveries = 0
    stop = asyncio.Event()
    polling = CountingWorker(
        container,
        SqlAlchemyTaskStore(factory),
        DroppingBus(),
        REGISTRY,
        WorkerConfig(poll_seconds=0.2, notifications_seconds=0.2),
    )
    running = asyncio.create_task(polling.run(stop))
    await asyncio.sleep(0.1)

    await enqueue(factory, Succeeds(), bus=DroppingBus())
    for _ in range(50):
        if log.calls:
            break
        await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(running, timeout=10)

    assert log.calls == [Succeeds.kind]
    assert CountingWorker.deliveries >= 2


async def test_a_fair_claim_takes_each_workspaces_oldest_before_a_floods_second(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """AV-6: one workspace queued five tasks first; a FIFO claim of two would take two of them
    and leave the other workspace's single task behind the whole flood."""
    flood, quiet = uuid.uuid4(), uuid.uuid4()
    async with factory() as session, session.begin():
        for minutes, workspace in [(10, flood), (9, flood), (8, flood), (7, flood), (1, quiet)]:
            await session.execute(
                text(
                    "INSERT INTO tasks (id, kind, payload, run_at, workspace_id) VALUES "
                    "(gen_random_uuid(), 'test.succeeds', '{}', "
                    "now() - make_interval(mins => :minutes), :workspace)"
                ),
                {"minutes": minutes, "workspace": workspace},
            )

    claimed = await SqlAlchemyTaskStore(factory).claim(
        "test.succeeds", 2, timedelta(seconds=60), fair=True
    )
    async with factory() as session:
        taken = (
            await session.execute(
                text("SELECT workspace_id FROM tasks WHERE state = 'running' ORDER BY run_at")
            )
        ).scalars()
        owners = list(taken)

    assert len(claimed) == 2
    assert owners == [flood, quiet]
