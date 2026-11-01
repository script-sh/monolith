"""What the gate leaves behind when it refuses, and what it writes when it passes.

These need a real database for two reasons. The rollback has to be the database's, not a fake's,
or "a failed publish mints nothing" is only a claim about a dictionary. And the compiled row's
foreign key is a plain one, so the order the two INSERTs are issued in is enforced by Postgres
rather than by anybody's intention.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from src.app.application.playbooks.dto.commands import (
    NewPlaybookCommand,
    NewStepCommand,
    NewVersionCommand,
)
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.domain.playbooks.errors.gate_errors import GateFailedError
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.steps.payloads.modules import CommandPayload, PackagePayload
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
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration

ALLOWED = NewStepCommand(payload=PackagePayload(module="package", name="nginx"))
REFUSED = NewStepCommand(payload=CommandPayload(module="command", argv=["bash", "-c", "id"]))


def creating(session: AsyncSession) -> CreatePlaybook:
    return CreatePlaybook(
        SqlAlchemyPlaybookRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyCompiledScriptRepository(session),
        stub_gate(),
        SqlAlchemyUnitOfWork(session),
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    )


def minting(session: AsyncSession) -> MintVersion:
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


async def counts(session: AsyncSession) -> tuple[int, int, int]:
    rows = await session.execute(
        text(
            "select (select count(*) from playbooks),"
            " (select count(*) from playbook_versions),"
            " (select count(*) from compiled_scripts)"
        )
    )
    playbooks, versions, compiled = rows.one()
    return int(playbooks), int(versions), int(compiled)


@pytest.fixture
async def owner(session: AsyncSession) -> UserId:
    return await insert_user(session, "gate@example.com", "gateuser")


class TestARefusedPublish:
    async def test_creating_leaves_no_playbook_at_all(
        self, session: AsyncSession, owner: UserId
    ) -> None:
        before = await counts(session)

        with pytest.raises(GateFailedError):
            await creating(session).execute(
                principal(owner),
                NewPlaybookCommand(title="Nginx", targets=("ubuntu",), steps=[REFUSED]),
            )

        await session.rollback()
        assert await counts(session) == before

    async def test_minting_leaves_the_playbook_on_its_previous_version(
        self, session: AsyncSession, owner: UserId
    ) -> None:
        """`version_number` must not count failures: a refused publish is not a version that
        happened to be bad, it is a version that never existed.
        """
        created = await creating(session).execute(
            principal(owner),
            NewPlaybookCommand(title="Nginx", targets=("ubuntu",), steps=[ALLOWED]),
        )
        await session.commit()
        before = await counts(session)

        with pytest.raises(GateFailedError):
            await minting(session).execute(
                principal(owner), PlaybookId(created.summary.id), NewVersionCommand(steps=[REFUSED])
            )

        await session.rollback()
        assert await counts(session) == before
        current = await session.execute(
            text("select current_version_id from playbooks where id = :id"),
            {"id": created.summary.id},
        )
        assert current.scalar_one() == created.current_version.id


class TestAPassedPublish:
    async def test_the_compiled_row_lands_after_the_version_it_points_at(
        self, session: AsyncSession, owner: UserId
    ) -> None:
        """The foreign key is a plain one - only `playbooks.current_version_id` is deferred, and
        only because that reference is circular - so issuing this INSERT before the version row
        fails on every publish rather than in some rare ordering.
        """
        created = await creating(session).execute(
            principal(owner),
            NewPlaybookCommand(title="Nginx", targets=("ubuntu",), steps=[ALLOWED]),
        )
        await session.commit()

        stored = await session.execute(
            text(
                "select convert_from(b.data, 'UTF8'), c.byte_size, c.content_hash "
                "from compiled_scripts c join blobs b on b.hash = c.content_hash "
                "where c.version_id = :v"
            ),
            {"v": created.current_version.id},
        )
        script, byte_size, content_hash = stored.one()

        assert script.startswith("#!/usr/bin/env bash")
        assert "apt-get install -y -- nginx" in script
        assert byte_size == len(script.encode())
        assert content_hash == hashlib.sha256(script.encode()).hexdigest()

    async def test_a_second_version_gets_its_own_row(
        self, session: AsyncSession, owner: UserId
    ) -> None:
        created = await creating(session).execute(
            principal(owner),
            NewPlaybookCommand(title="Nginx", targets=("ubuntu",), steps=[ALLOWED]),
        )
        await session.commit()

        minted = await minting(session).execute(
            principal(owner),
            PlaybookId(created.summary.id),
            NewVersionCommand(
                steps=[
                    ALLOWED,
                    NewStepCommand(payload=PackagePayload(module="package", name="curl")),
                ]
            ),
        )
        await session.commit()

        rows = await session.execute(text("select count(*) from compiled_scripts"))
        assert rows.scalar_one() == 2
        second = await session.execute(
            text(
                "select convert_from(b.data, 'UTF8') from compiled_scripts c "
                "join blobs b on b.hash = c.content_hash where c.version_id = :v"
            ),
            {"v": minted.id},
        )
        assert "apt-get install -y -- curl" in second.scalar_one()
