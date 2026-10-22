from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import assert_can_access
from src.app.application.playbooks.mappers.playbook_dto_mapper import playbook_summary
from src.app.domain.playbooks.errors.playbook_errors import (
    ConfirmationMismatchError,
    PlaybookNotFoundError,
)
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.dto.playbook_dto import PlaybookSummaryDTO
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.os_target import Visibility
    from src.app.domain.users.value_objects.user_id import UserId


class RenamePlaybook:
    """The only mutable thing about a playbook. os_target and context look mutable but are
    defaults for the next mint, set by supplying them to that mint - editing them here would
    suggest they change something about an already-issued link, which they do not."""

    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._compiled = compiled
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: UserId, playbook_id: PlaybookId, title: str
    ) -> PlaybookSummaryDTO:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can_access(actor, playbook)

        renamed = PlaybookTitle(title)
        playbook.rename(renamed)
        await self._playbooks.rename(playbook.id, renamed, playbook.updated_at)
        await self._unit_of_work.commit()

        version = await self._versions.get_current(playbook_id)
        if version is None:
            raise PlaybookNotFoundError
        return playbook_summary(
            playbook, version, pullable=await self._compiled.get(version.id) is not None
        )


class SetPlaybookAccess:
    """Who may pull this playbook, and by which of the two URL forms.

    Separate from `RenamePlaybook` because the write is: renaming goes through the blanket
    `update`, which refuses to touch the access columns, while this issues a targeted UPDATE of
    only the fields supplied. Folding them together would let a rename restore a visibility it
    read before the change - both requests answering 200, one of them silently undone.
    """

    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._compiled = compiled
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        actor: UserId,
        playbook_id: PlaybookId,
        *,
        visibility: Visibility | None,
        latest_link_enabled: bool | None,
    ) -> PlaybookSummaryDTO:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can_access(actor, playbook)

        now = datetime.now(UTC)
        await self._playbooks.set_access(
            playbook_id,
            visibility=visibility,
            latest_link_enabled=latest_link_enabled,
            at=now,
        )
        await self._unit_of_work.commit()

        playbook.set_access(visibility=visibility, latest_link_enabled=latest_link_enabled, at=now)
        version = await self._versions.get_current(playbook_id)
        if version is None:
            raise PlaybookNotFoundError
        return playbook_summary(
            playbook, version, pullable=await self._compiled.get(version.id) is not None
        )


class DeletePlaybook:
    """Soft-deletes the playbook AND revokes every one of its versions, so the pull URLs die.

    That is the deliberate contrast with what happens when an account is purged: there the
    owner made no decision about their links, so public content survives under the ghost;
    here the owner acted explicitly on their own playbook, and their expectation is the one
    to honour. There is no undo, which is why it takes the title back as confirmation.
    """

    def __init__(self, playbooks: PlaybookRepository, unit_of_work: UnitOfWork) -> None:
        self._playbooks = playbooks
        self._unit_of_work = unit_of_work

    async def execute(self, actor: UserId, playbook_id: PlaybookId, confirm_title: str) -> None:
        # The same lock MintVersion takes, which is what stops a version minted concurrently
        # from escaping the revocation sweep and leaving a live pull URL behind.
        playbook = await self._playbooks.lock(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can_access(actor, playbook)

        if confirm_title.strip() != playbook.title.value:
            raise ConfirmationMismatchError

        now = datetime.now(UTC)
        playbook.soft_delete(now)
        await self._playbooks.update(playbook)
        await self._playbooks.revoke_all_versions(playbook_id, now)
        await self._unit_of_work.commit()
