from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.playbooks.dto.playbook_dto import PullsDTO
from src.app.application.playbooks.mappers.playbook_dto_mapper import version_to_dto
from src.app.application.playbooks.services.short_ids import issue_short_id
from src.app.application.playbooks.services.step_assembly import (
    assemble_steps,
    indexed_documents,
    parse_targets,
)
from src.app.application.playbooks.services.version_holds import refuse_violations
from src.app.application.playbooks.tasks import schedule_analysis
from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
from src.app.domain.playbooks.errors.playbook_errors import (
    PlaybookNotFoundError,
    VersionUnchangedError,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.version_fingerprint import fingerprint_of

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.dto.commands import NewVersionCommand
    from src.app.application.playbooks.dto.playbook_dto import VersionDTO
    from src.app.application.playbooks.services.approval_requests import ApprovalRequests
    from src.app.application.playbooks.services.gate import PublishGate
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository


class MintVersion:
    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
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
        self._policies = policies
        self._playbooks = playbooks
        self._versions = versions
        self._steps = steps
        self._compiled = compiled
        self._gate = gate
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, command: NewVersionCommand
    ) -> VersionDTO:
        minted = await self.mint(actor, playbook_id, command)
        await self._unit_of_work.commit()
        return minted

    async def mint(
        self, actor: Principal, playbook_id: PlaybookId, command: NewVersionCommand
    ) -> VersionDTO:
        # Canonicalised before the lock is taken: it is pure computation and touches no
        # database, so doing it under the lock would hold up every other writer for nothing.
        canonical, version_steps = assemble_steps(command.steps)

        # The lock, and everything that depends on it. Taken playbook-first on every write
        # path, so the two of them share one lock order and cannot form a cycle.
        playbook = await self._playbooks.lock(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.EDIT)
        policy = await self._policies.get(playbook.workspace_id)
        refuse_violations(policy, indexed_documents(canonical, version_steps))

        # None means inherit the current default; a value is used here AND becomes the new
        # default. An explicitly empty context is not None, so it clears rather than inherits.
        targets = parse_targets(command.targets) if command.targets else playbook.targets
        context = playbook.context if command.context is None else command.context

        current = await self._versions.get_current(playbook_id)
        if current is not None and current.fingerprint == fingerprint_of(
            targets, context, version_steps
        ):
            # Before any write, before a version number or an id is allocated, and
            # deliberately without a commit: the request scope rolls the read-only
            # transaction back. Refusing beats returning the existing version, which would
            # leave the client unable to tell a save from nothing-to-save.
            raise VersionUnchangedError

        candidate = PlaybookVersion.mint(
            id=VersionId.generate(),
            short_id=await issue_short_id(self._playbooks),
            playbook_id=playbook_id,
            version_number=await self._versions.next_version_number(playbook_id),
            targets=targets,
            context=context,
            steps=version_steps,
            restored_from=command.restored_from,
        )
        # The gate runs before any write: a version that cannot be served must not reach a
        # table of immutable facts, and a failure here has to leave version_number unmoved.
        # It runs under the lock, unlike the canonicalisation above, because the effective
        # context is only known once the locked read has happened - a cost of up to the
        # checker's timeout, paid against one playbook's row and therefore one owner.
        compiled = await self._gate.verify(candidate, canonical)

        await self._steps.store_all(canonical)
        await self._versions.add(candidate)
        # After the version row exists, never before: compiled_scripts.version_id is a plain
        # foreign key - only playbooks.current_version_id is deferred, and only because that
        # one reference is circular - so the reverse order fails on every publish.
        await self._compiled.add(compiled)
        playbook.point_at(candidate)
        await self._playbooks.update(playbook)
        if policy.four_eyes:
            # FOUR_EYES_SPEC F3: published, and waiting for somebody else.
            await self._approvals.request(
                candidate,
                workspace_id=playbook.workspace_id,
                title=playbook.title.value,
                by=actor.user_id,
                at=datetime.now(UTC),
            )
        else:
            await self._approvals.not_needed(candidate)
        await schedule_analysis(self._tasks, candidate.id, playbook.workspace_id)

        # Never pulled by construction: its id was generated in this transaction.
        return version_to_dto(
            candidate,
            {step.hash_id: step.document for step in canonical},
            pullable=True,
            pulls=PullsDTO.never(),
        )
