"""Deleting a playbook must not leave a live pull URL behind.

This is the most damaging silent failure in the slice: a version minted while a delete is in
flight, on a playbook the owner believes they destroyed, serving a script to anyone holding
the link. Both paths take the same row lock, which is the only thing that serialises them.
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
from src.app.application.playbooks.use_cases.edit_playbook import DeletePlaybook
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.domain.playbooks.errors.playbook_errors import PlaybookNotFoundError
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.infrastructure.persistence.sqlalchemy.repositories.change_request_repository import (
    SqlAlchemyChangeRequestRepository,
)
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


async def _live_versions(engine: AsyncEngine, playbook_id: PlaybookId) -> int:
    async with async_sessionmaker(engine)() as opened:
        count = await opened.scalar(
            text(
                "SELECT count(*) FROM playbook_versions "
                "WHERE playbook_id = :pb AND revoked_at IS NULL"
            ),
            {"pb": playbook_id.value},
        )
    assert count is not None
    return int(count)


@pytest.fixture
async def owned(migrated_url: str, session: AsyncSession) -> tuple[AsyncEngine, UserId, PlaybookId]:
    owner = await insert_user(session, "revoke@example.com", "revokeuser")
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
    await session.commit()
    return create_async_engine(migrated_url), owner, PlaybookId(created.summary.id)


async def test_deleting_revokes_every_version(
    owned: tuple[AsyncEngine, UserId, PlaybookId],
) -> None:
    engine, owner, playbook_id = owned
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as opened:
            await MintVersion(
                SqlAlchemyPlaybookRepository(opened),
                SqlAlchemyVersionRepository(opened),
                SqlAlchemyStepRepository(opened),
                SqlAlchemyCompiledScriptRepository(opened),
                stub_gate(),
                SqlAlchemyUnitOfWork(opened),
                NoPolicy(),
                NoApprovals(),
                RecordingTasks(),
            ).execute(principal(owner), playbook_id, NewVersionCommand(steps=[_step("curl")]))

        async with factory() as opened:
            await DeletePlaybook(
                SqlAlchemyPlaybookRepository(opened),
                SqlAlchemyChangeRequestRepository(opened),
                SqlAlchemyUnitOfWork(opened),
            ).execute(principal(owner), playbook_id, "Nginx")

        assert await _live_versions(engine, playbook_id) == 0
    finally:
        await engine.dispose()


async def test_minting_on_a_deleted_playbook_is_refused(
    owned: tuple[AsyncEngine, UserId, PlaybookId],
) -> None:
    """The delete-first ordering, made deterministic by committing it first.

    The mint's read filters deleted_at IS NULL, so it finds nothing to mint on and the
    playbook cannot acquire a version after its links were revoked.
    """
    engine, owner, playbook_id = owned
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as opened:
            await DeletePlaybook(
                SqlAlchemyPlaybookRepository(opened),
                SqlAlchemyChangeRequestRepository(opened),
                SqlAlchemyUnitOfWork(opened),
            ).execute(principal(owner), playbook_id, "Nginx")

        async with factory() as opened:
            with pytest.raises(PlaybookNotFoundError):
                await MintVersion(
                    SqlAlchemyPlaybookRepository(opened),
                    SqlAlchemyVersionRepository(opened),
                    SqlAlchemyStepRepository(opened),
                    SqlAlchemyCompiledScriptRepository(opened),
                    stub_gate(),
                    SqlAlchemyUnitOfWork(opened),
                    NoPolicy(),
                    NoApprovals(),
                    RecordingTasks(),
                ).execute(principal(owner), playbook_id, NewVersionCommand(steps=[_step("curl")]))

        assert await _live_versions(engine, playbook_id) == 0
    finally:
        await engine.dispose()


async def test_concurrent_mint_and_delete_leave_nothing_live(
    owned: tuple[AsyncEngine, UserId, PlaybookId],
) -> None:
    """A smoke check over both orderings at once, and NOT a proof that the lock is present:
    the damaging interleaving needs the delete to commit between the mint's read and its
    write, which cannot be forced from outside. Removing the lock leaves this green.

    What actually prevents that interleaving - both write paths taking the same row lock - is
    asserted structurally in tests/unit/application/test_write_paths_lock.py.
    """
    engine, owner, playbook_id = owned
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def mint() -> object:
        async with factory() as opened:
            try:
                return await MintVersion(
                    SqlAlchemyPlaybookRepository(opened),
                    SqlAlchemyVersionRepository(opened),
                    SqlAlchemyStepRepository(opened),
                    SqlAlchemyCompiledScriptRepository(opened),
                    stub_gate(),
                    SqlAlchemyUnitOfWork(opened),
                    NoPolicy(),
                    NoApprovals(),
                    RecordingTasks(),
                ).execute(principal(owner), playbook_id, NewVersionCommand(steps=[_step("curl")]))
            except PlaybookNotFoundError as gone:
                return gone

    async def delete() -> None:
        async with factory() as opened:
            await DeletePlaybook(
                SqlAlchemyPlaybookRepository(opened),
                SqlAlchemyChangeRequestRepository(opened),
                SqlAlchemyUnitOfWork(opened),
            ).execute(principal(owner), playbook_id, "Nginx")

    try:
        await asyncio.gather(mint(), delete())

        assert await _live_versions(engine, playbook_id) == 0
    finally:
        await engine.dispose()
