"""Rollback (`ROLLBACK_SPEC.md`): an earlier version restored forward, through the mint path."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pydantic import TypeAdapter

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.playbooks.dto.commands import NewStepCommand, NewVersionCommand
from src.app.domain.playbooks.errors.playbook_errors import (
    PlaybookNotFoundError,
    VersionNotFoundError,
    VersionRevokedError,
)
from src.app.domain.steps.payloads.modules import StepPayload

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.playbooks.dto.playbook_dto import VersionDTO
    from src.app.application.playbooks.use_cases.mint_version import MintVersion
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.steps.repositories.step_repository import StepRepository

_PAYLOADS: Final = TypeAdapter[StepPayload](StepPayload)


class RestoreVersion:
    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        steps: StepRepository,
        mint: MintVersion,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._steps = steps
        self._mint = mint

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, version_id: VersionId
    ) -> VersionDTO:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None or not playbook.is_active:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.EDIT)
        found = await self._versions.get_with_playbook(version_id)
        if found is None or found[0].playbook_id != playbook_id:
            raise VersionNotFoundError
        version = found[0]
        if version.is_revoked:
            raise VersionRevokedError
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        return await self._mint.execute(
            actor,
            playbook_id,
            NewVersionCommand(
                steps=[
                    NewStepCommand(
                        payload=_PAYLOADS.validate_python(dict(stored[step.step_hash].payload)),
                        context=step.context,
                    )
                    for step in version.steps
                ],
                targets=[target.value for target in version.targets],
                context=version.context,
                restored_from=version.id,
            ),
        )
