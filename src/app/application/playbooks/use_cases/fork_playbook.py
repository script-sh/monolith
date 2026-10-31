"""`POST /playbooks/fork` (`FORK_SPEC.md`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pydantic import TypeAdapter

from src.app.application.common.policies.access_policy import Permission, can
from src.app.application.playbooks.dto.commands import NewPlaybookCommand, NewStepCommand
from src.app.domain.playbooks.errors.playbook_errors import VersionNotFoundError
from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.domain.playbooks.value_objects.playbook_title import MAX_TITLE_LENGTH
from src.app.domain.steps.payloads.modules import StepPayload

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.playbooks.dto.playbook_dto import PlaybookDetailDTO
    from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

_PAYLOADS: Final[TypeAdapter[StepPayload]] = TypeAdapter(StepPayload)
_SUFFIX: Final = " (fork)"


@dataclass(frozen=True, slots=True)
class ForkCommand:
    version_id: VersionId
    workspace_id: WorkspaceId | None = None
    title: str | None = None


def fork_title(source: str) -> str:
    """K6: the source's title marked as a fork, cut so the mark always fits."""
    return source[: MAX_TITLE_LENGTH - len(_SUFFIX)].rstrip() + _SUFFIX


class ForkPlaybook:
    def __init__(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        workspaces: WorkspaceRepository,
        approvals: ApprovalRepository,
        policies: WorkspacePolicyRepository,
        create: CreatePlaybook,
    ) -> None:
        self._versions = versions
        self._steps = steps
        self._workspaces = workspaces
        self._approvals = approvals
        self._policies = policies
        self._create = create

    async def execute(self, actor: Principal, command: ForkCommand) -> PlaybookDetailDTO:
        found = await self._versions.get_with_playbook(command.version_id)
        if found is None or not await self._readable(actor, *found):
            raise VersionNotFoundError
        version, playbook = found
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        steps = [
            NewStepCommand(
                payload=_PAYLOADS.validate_python(dict(stored[step.step_hash].payload)),
                context=step.context,
            )
            for step in version.steps
        ]
        return await self._create.publish(
            actor,
            NewPlaybookCommand(
                title=command.title or fork_title(playbook.title.value),
                targets=[target.value for target in version.targets.values],
                steps=steps,
                context=version.context,
                workspace_id=command.workspace_id,
            ),
            forked_from=version.id,
            private=playbook.visibility is not Visibility.PUBLIC,
        )

    async def _readable(
        self, actor: Principal, version: PlaybookVersion, playbook: Playbook
    ) -> bool:
        """K2: a member reads anything in the workspace; anybody else only what an anonymous
        pull would be served."""
        if can(actor, playbook.workspace_id, Permission.VIEW):
            return True
        if not playbook.is_public or version.revoked_at is not None:
            return False
        if await self._workspaces.get(playbook.workspace_id) is None:
            return False
        approval = await self._approvals.get(version.id)
        if approval is None:
            return True
        if approval.state is ApprovalState.REJECTED:
            return False
        four_eyes = (await self._policies.get(playbook.workspace_id)).four_eyes
        return not approval.blocks(four_eyes=four_eyes)
