"""The CAS: one row per distinct action, no matter how many playbooks reach for it, and no
deadlock when two of them reach at once."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)
from tests.integration._playbook_factory import build, insert_user, package_step

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


async def _count(session: AsyncSession, table: str) -> int:
    count = await session.scalar(text(f"SELECT count(*) FROM {table}"))
    assert count is not None
    return int(count)


async def test_two_playbooks_sharing_a_step_store_it_once(session: AsyncSession) -> None:
    """The whole point of content addressing: identical actions are one row, however many
    assemblies point at them."""
    steps = SqlAlchemyStepRepository(session)
    playbooks = SqlAlchemyPlaybookRepository(session)
    user = await insert_user(session, "one@example.com", "oneuser")
    shared = package_step("nginx")

    for title in ("First", "Second"):
        playbook, version = build(user_id=user, steps=[shared], title=title)
        await steps.store_all([shared])
        await playbooks.add(playbook, version)
    await session.commit()

    assert await _count(session, "steps") == 1
    assert await _count(session, "playbook_version_steps") == 2


async def test_one_version_may_run_the_same_step_twice(session: AsyncSession) -> None:
    """Legal because the primary key is (version_id, step_index), not (version_id, step_id) -
    deduplication collapses the payload, and the index carries the ordering."""
    steps = SqlAlchemyStepRepository(session)
    playbooks = SqlAlchemyPlaybookRepository(session)
    user = await insert_user(session, "two@example.com", "twouser")
    repeated = package_step("curl")

    playbook, version = build(user_id=user, steps=[repeated, repeated])
    await steps.store_all([repeated, repeated])
    await playbooks.add(playbook, version)
    await session.commit()

    assert await _count(session, "steps") == 1
    indices = list(
        await session.scalars(text("SELECT step_index FROM playbook_version_steps ORDER BY 1"))
    )
    assert indices == [0, 1]


async def test_overlapping_batches_in_opposite_order_do_not_deadlock(migrated_url: str) -> None:
    """Concurrent overlapping writes converge on one row per hash, whoever gets there first.

    This is NOT a deadlock reproduction, and it should not be read as one: the window is
    microseconds wide, and removing the hash ordering from the repository leaves this test
    green. The ordering rule that actually prevents the deadlock is pinned directly, in
    tests/unit/infrastructure/test_step_insert_order.py.
    """
    engine = create_async_engine(migrated_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    batch = [package_step(name) for name in ("alpha", "bravo", "charlie", "delta")]

    async def store(order: list[int]) -> None:
        async with factory() as opened:
            await SqlAlchemyStepRepository(opened).store_all([batch[index] for index in order])
            await asyncio.sleep(0.05)
            await opened.commit()

    try:
        async with asyncio.timeout(20):
            await asyncio.gather(store([0, 1, 2, 3]), store([3, 2, 1, 0]))
        # Counted by hash rather than globally: this test brings its own engine and so runs
        # outside the truncating fixture.
        async with factory() as opened:
            stored = set(
                await opened.scalars(
                    text("SELECT hash_id FROM steps WHERE hash_id = ANY(:hashes)"),
                    {"hashes": [step.hash_id.value for step in batch]},
                )
            )
        assert stored == {step.hash_id.value for step in batch}
    finally:
        await engine.dispose()
