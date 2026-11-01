"""Two real sessions minting on one playbook.

The row lock is what makes max(version_number)+1 correct and what makes the unchanged-save
check free of a window between reading the current version and deciding. Without it, two
identical saves both read version n, both conclude "changed", and both succeed - producing
exactly the duplicate history entry the 409 exists to prevent.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.playbooks.dto.commands import (
    NewPlaybookCommand,
    NewStepCommand,
    NewVersionCommand,
)
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.domain.playbooks.errors.playbook_errors import VersionUnchangedError
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.infrastructure.persistence.sqlalchemy.repositories.compiled_script_repository import (
    SqlAlchemyCompiledScriptRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.version_repository import (
    SqlAlchemyVersionRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests._doubles import NoApprovals, NoPolicy, RecordingTasks, principal, stub_gate
from tests.integration._playbook_factory import insert_user

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration


def _step(name: str) -> NewStepCommand:
    return NewStepCommand(payload=PackagePayload(module="package", name=name))


def _mint_for(session: AsyncSession) -> MintVersion:
    return MintVersion(
        SqlAlchemyPlaybookRepository(session),
        SqlAlchemyVersionRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyCompiledScriptRepository(session),
        stub_gate(),
        SqlAlchemyUnitOfWork(session),
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    )


async def _create(session: AsyncSession, owner: UserId) -> PlaybookId:
    created = await CreatePlaybook(
        SqlAlchemyPlaybookRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyCompiledScriptRepository(session),
        stub_gate(),
        SqlAlchemyUnitOfWork(session),
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    ).execute(
        principal(owner),
        NewPlaybookCommand(title="Nginx", targets=("ubuntu",), steps=[_step("nginx")]),
    )
    return PlaybookId(created.summary.id)


async def _race(
    engine: AsyncEngine, owner: UserId, playbook_id: PlaybookId, names: tuple[str, str]
) -> list[object]:
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def mint(name: str) -> object:
        async with factory() as opened:
            try:
                return await _mint_for(opened).execute(
                    principal(owner), playbook_id, NewVersionCommand(steps=[_step(name)])
                )
            except Exception as failure:
                return failure

    return list(await asyncio.gather(mint(names[0]), mint(names[1])))


@pytest.fixture
async def owned(migrated_url: str, session: AsyncSession) -> tuple[AsyncEngine, UserId, PlaybookId]:
    owner = await insert_user(session, "race@example.com", "raceuser")
    playbook_id = await _create(session, owner)
    await session.commit()
    return create_async_engine(migrated_url), owner, playbook_id


async def test_two_different_saves_become_two_consecutive_versions(
    owned: tuple[AsyncEngine, UserId, PlaybookId],
) -> None:
    """The loser is released, re-reads the row it was waiting on, and allocates from what the
    winner actually committed - not from the snapshot it started with."""
    engine, owner, playbook_id = owned
    try:
        results = await _race(engine, owner, playbook_id, ("curl", "wget"))

        assert not any(isinstance(result, Exception) for result in results), results
        numbers = sorted(result.version_number for result in results)  # type: ignore[attr-defined]
        assert numbers == [2, 3]
    finally:
        await engine.dispose()


async def test_two_identical_saves_produce_one_version_and_one_409(
    owned: tuple[AsyncEngine, UserId, PlaybookId],
) -> None:
    """Without the lock both would read version 1, both conclude the content changed, and
    both mint - which is the duplicate the rule exists to prevent."""
    engine, owner, playbook_id = owned
    try:
        results = await _race(engine, owner, playbook_id, ("curl", "curl"))

        refused = [r for r in results if isinstance(r, VersionUnchangedError)]
        minted = [r for r in results if not isinstance(r, Exception)]
        assert len(refused) == 1, results
        assert len(minted) == 1, results

        async with async_sessionmaker(engine)() as opened:
            count = await opened.scalar(
                text("SELECT count(*) FROM playbook_versions WHERE playbook_id = :pb"),
                {"pb": playbook_id.value},
            )
        assert count == 2
    finally:
        await engine.dispose()
