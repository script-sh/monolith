"""Builders shared by the integration tests that need real rows in the playbook tables."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from src.app.domain.playbooks.entities.playbook import Playbook
from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
from src.app.domain.playbooks.value_objects.short_id import ShortId
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.domain.steps.services.step_factory import CanonicalStep, canonical_step
from src.app.domain.users.value_objects.user_id import UserId
from tests._doubles import personal_workspace

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession


async def insert_user(session: AsyncSession, email: str, username: str) -> UserId:
    user_id = await session.scalar(
        text(
            "INSERT INTO users (email, username, confusable_skeleton, username_claimed_at) "
            "VALUES (:email, :username, :username, now()) RETURNING id"
        ),
        {"email": email, "username": username},
    )
    assert user_id is not None
    # What registration does in the same transaction (WORKSPACES_SPEC K4).
    workspace_id = personal_workspace(UserId(user_id)).value
    await session.execute(
        text(
            "INSERT INTO workspaces (id, kind, name, personal_owner_id) "
            "VALUES (:id, 'personal', 'Personal', :user_id)"
        ),
        {"id": workspace_id, "user_id": user_id},
    )
    await session.execute(
        text(
            "INSERT INTO workspace_members (workspace_id, user_id, role) "
            "VALUES (:id, :user_id, 'owner')"
        ),
        {"id": workspace_id, "user_id": user_id},
    )
    return UserId(user_id)


def package_step(name: str) -> CanonicalStep:
    return canonical_step(PackagePayload(module="package", name=name))


def build(
    *,
    user_id: UserId,
    steps: Sequence[CanonicalStep],
    title: str = "Nginx on a fresh box",
    context: StepContext | None = None,
    step_contexts: Sequence[StepContext] | None = None,
) -> tuple[Playbook, PlaybookVersion]:
    """Mirrors what the use case will do: both ids up front, because the playbook row is
    written first and points at a version row that does not exist yet."""
    playbook_id = PlaybookId.generate()
    version_id = VersionId.generate()
    now = datetime.now(UTC)
    contexts = list(step_contexts or [StepContext() for _ in steps])
    version = PlaybookVersion.mint(
        short_id=ShortId.random(),
        id=version_id,
        playbook_id=playbook_id,
        version_number=1,
        targets=Targets.of([OsTarget.UBUNTU]),
        context=context or StepContext(),
        steps=[
            VersionStep(index=index, step_hash=step.hash_id, context=contexts[index])
            for index, step in enumerate(steps)
        ],
        at=now,
    )
    playbook = Playbook.create(
        short_id=ShortId.random(),
        id=playbook_id,
        workspace_id=personal_workspace(user_id),
        user_id=user_id,
        title=PlaybookTitle(title),
        targets=Targets.of([OsTarget.UBUNTU]),
        context=context or StepContext(),
        current_version_id=version_id,
        created_at=now,
    )
    return playbook, version


async def read_payload(session: AsyncSession, hash_id: str) -> dict[str, Any]:
    payload = await session.scalar(
        text("SELECT payload FROM steps WHERE hash_id = :hash_id"), {"hash_id": hash_id}
    )
    assert payload is not None
    return dict(payload)
