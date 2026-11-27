from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.playbooks.dto.playbook_dto import PlaybookInsightDTO, PullsDTO
from src.app.application.playbooks.mappers.playbook_dto_mapper import playbook_detail
from src.app.application.playbooks.services.short_ids import issue_short_id
from src.app.application.playbooks.services.step_assembly import (
    assemble_steps,
    indexed_documents,
    parse_targets,
)
from src.app.application.playbooks.services.version_holds import refuse_violations
from src.app.application.playbooks.tasks import schedule_analysis
from src.app.domain.playbooks.entities.playbook import Playbook
from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
from src.app.domain.steps.payloads.context import StepContext

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.dto.commands import NewPlaybookCommand
    from src.app.application.playbooks.dto.playbook_dto import PlaybookDetailDTO
    from src.app.application.playbooks.services.approval_requests import ApprovalRequests
    from src.app.application.playbooks.services.gate import PublishGate
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository


@dataclass(frozen=True, slots=True)
class CreatedPlaybook:
    playbook: Playbook
    version: PlaybookVersion
    detail: PlaybookDetailDTO


class CreatePlaybook:
    """Creates the playbook and its version 1 in one transaction.

    Into the workspace the command names, or the caller's personal one; creating there needs
    edit (WORKSPACES_SPEC K10). The caller is recorded as the author.
    """

    def __init__(
        self,
        playbooks: PlaybookRepository,
        steps: StepRepository,
        compiled: CompiledScriptRepository,
        gate: PublishGate,
        unit_of_work: UnitOfWork,
        policies: WorkspacePolicyRepository,
        approvals: ApprovalRequests,
        tasks: TaskQueue,
    ) -> None:
        self._approvals = approvals
        self._tasks = tasks
        self._playbooks = playbooks
        self._steps = steps
        self._compiled = compiled
        self._gate = gate
        self._unit_of_work = unit_of_work
        self._policies = policies

    async def execute(self, actor: Principal, command: NewPlaybookCommand) -> PlaybookDetailDTO:
        return await self.publish(actor, command)

    async def publish(
        self,
        actor: Principal,
        command: NewPlaybookCommand,
        *,
        forked_from: VersionId | None = None,
        private: bool = False,
    ) -> PlaybookDetailDTO:
        """`forked_from` and `private` are the fork's (FORK_SPEC K3, K5); a plain create
        leaves both alone."""
        created = await self.create(actor, command, forked_from=forked_from, private=private)
        await self._unit_of_work.commit()
        return created.detail

    async def create(
        self,
        actor: Principal,
        command: NewPlaybookCommand,
        *,
        forked_from: VersionId | None = None,
        private: bool = False,
    ) -> CreatedPlaybook:
        workspace_id = command.workspace_id or actor.personal_workspace_id
        assert_can(actor, workspace_id, Permission.EDIT)
        title = PlaybookTitle(command.title)
        targets = parse_targets(command.targets)
        context = command.context or StepContext()
        canonical, version_steps = assemble_steps(command.steps)
        policy = await self._policies.get(workspace_id)
        refuse_violations(policy, indexed_documents(canonical, version_steps))

        # Both ids are generated here and nowhere else - not in the entity factories, not in
        # the repository, not by the database. The playbook row is written first pointing at
        # a version row that does not exist yet, so the only component that can own identity
        # is the one that can see both ids at once.
        playbook_id = PlaybookId.generate()
        version_id = VersionId.generate()
        version_short = await issue_short_id(self._playbooks)
        playbook_short = await issue_short_id(self._playbooks)
        while playbook_short == version_short:
            playbook_short = await issue_short_id(self._playbooks)

        version = PlaybookVersion.mint(
            id=version_id,
            short_id=version_short,
            playbook_id=playbook_id,
            version_number=1,
            targets=targets,
            context=context,
            steps=version_steps,
        )
        playbook = Playbook.create(
            id=playbook_id,
            short_id=playbook_short,
            workspace_id=workspace_id,
            user_id=actor.user_id,
            title=title,
            targets=targets,
            context=context,
            current_version_id=version_id,
            forked_from=forked_from,
        )
        if private:
            playbook.set_access(visibility=Visibility.PRIVATE)

        compiled = await self._gate.verify(version, canonical)

        await self._steps.store_all(canonical)
        await self._playbooks.add(playbook, version)
        # After `add`, which writes the playbook row and then the version row this one points
        # at. The create path takes no lock and needs none: nothing else can reference an id
        # that has not been returned to anyone yet.
        await self._compiled.add(compiled)
        if policy.four_eyes:
            # FOUR_EYES_SPEC F3: published, and waiting for somebody else.
            await self._approvals.request(
                version,
                workspace_id=workspace_id,
                title=title.value,
                by=actor.user_id,
                at=datetime.now(UTC),
            )
        else:
            await self._approvals.not_needed(version)
        await schedule_analysis(self._tasks, version.id, workspace_id)

        # Assembled from what is already in memory: re-reading would cost a round trip to
        # learn what this transaction just wrote.
        # True by construction: the gate wrote the compiled row in this transaction, and a
        # publish that did not would have raised instead of reaching here.
        # Untagged and never pulled for the same reason: nobody has been handed its id yet.
        return CreatedPlaybook(
            playbook,
            version,
            playbook_detail(
                playbook,
                version,
                {step.hash_id: step.document for step in canonical},
                pullable=True,
                insight=PlaybookInsightDTO.fresh(),
                current_pulls=PullsDTO.never(),
            ),
        )
