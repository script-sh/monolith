from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.playbooks.mappers.playbook_dto_mapper import playbook_summary
from src.app.application.playbooks.services.version_holds import refuse_violations
from src.app.domain.playbooks.errors.playbook_errors import (
    ConfirmationMismatchError,
    PlaybookNotFoundError,
)
from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
from src.app.domain.playbooks.value_objects.tag import normalize_tags
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.dto.playbook_dto import PlaybookSummaryDTO
    from src.app.application.playbooks.services.approval_requests import ApprovalRequests
    from src.app.application.playbooks.services.insights import PlaybookInsights
    from src.app.domain.catalog.listing import ListingRepository
    from src.app.domain.change_requests.request import ChangeRequestRepository
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.tag_repository import TagRepository
    from src.app.domain.playbooks.repositories.version_policy_repository import (
        VersionPolicyRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId


async def _summary(
    versions: VersionRepository,
    compiled: CompiledScriptRepository,
    insights: PlaybookInsights,
    playbook: Playbook,
) -> PlaybookSummaryDTO:
    """Read after the commit, so the summary shows what was stored rather than what this
    request believes it stored."""
    version = await versions.get_current(playbook.id)
    if version is None:
        raise PlaybookNotFoundError
    return playbook_summary(
        playbook,
        version,
        pullable=version.id in await compiled.exists_for([version.id]),
        insight=await insights.for_playbook(playbook.id),
        current_pulls=await insights.for_version(version.id),
    )


class RenamePlaybook:
    """The only mutable thing about a playbook. os_target and context look mutable but are
    defaults for the next mint, set by supplying them to that mint - editing them here would
    suggest they change something about an already-issued link, which they do not."""

    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        insights: PlaybookInsights,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._compiled = compiled
        self._insights = insights
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, title: str
    ) -> PlaybookSummaryDTO:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.EDIT)

        renamed = PlaybookTitle(title)
        playbook.rename(renamed)
        await self._playbooks.rename(playbook.id, renamed, playbook.updated_at)
        await self._unit_of_work.commit()

        return await _summary(self._versions, self._compiled, self._insights, playbook)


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
        insights: PlaybookInsights,
        listings: ListingRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._compiled = compiled
        self._insights = insights
        self._listings = listings
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        actor: Principal,
        playbook_id: PlaybookId,
        *,
        visibility: Visibility | None,
        latest_link_enabled: bool | None,
    ) -> PlaybookSummaryDTO:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.MANAGE)

        now = datetime.now(UTC)
        await self._playbooks.set_access(
            playbook_id,
            visibility=visibility,
            latest_link_enabled=latest_link_enabled,
            at=now,
        )
        if visibility is not None and visibility is not Visibility.PUBLIC:
            # CATALOG_SPEC L2: or turning it public again would silently relist it.
            await self._listings.unlist(playbook_id)
        await self._unit_of_work.commit()

        playbook.set_access(visibility=visibility, latest_link_enabled=latest_link_enabled, at=now)
        return await _summary(self._versions, self._compiled, self._insights, playbook)


class SetPlaybookTags:
    """Replaces the whole set; an empty list clears it.

    Tags are live metadata, like access: not frozen into a version, not hashed, and they do not
    move `updated_at` - tagging a pile of old playbooks must not reshuffle the list, which is
    ordered by it. The row lock is what serialises two replacements of the same set, whose
    delete-then-insert would otherwise interleave into a primary-key collision.
    """

    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        tags: TagRepository,
        insights: PlaybookInsights,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._compiled = compiled
        self._tags = tags
        self._insights = insights
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, tags: Sequence[str]
    ) -> PlaybookSummaryDTO:
        normalized = normalize_tags(tags)
        playbook = await self._playbooks.lock(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.EDIT)

        await self._tags.replace(playbook_id, normalized)
        await self._unit_of_work.commit()
        return await _summary(self._versions, self._compiled, self._insights, playbook)


class DeletePlaybook:
    """Soft-deletes the playbook AND revokes every one of its versions, so the pull URLs die.

    That is the deliberate contrast with what happens when an account is purged: there the
    owner made no decision about their links, so public content survives under the ghost;
    here the owner acted explicitly on their own playbook, and their expectation is the one
    to honour. There is no undo, which is why it takes the title back as confirmation.
    """

    def __init__(
        self,
        playbooks: PlaybookRepository,
        requests: ChangeRequestRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._playbooks = playbooks
        self._requests = requests
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, playbook_id: PlaybookId, confirm_title: str) -> None:
        # The same lock MintVersion takes, which is what stops a version minted concurrently
        # from escaping the revocation sweep and leaving a live pull URL behind.
        playbook = await self._playbooks.lock(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.MANAGE)

        if confirm_title.strip() != playbook.title.value:
            raise ConfirmationMismatchError

        now = datetime.now(UTC)
        playbook.soft_delete(now)
        await self._playbooks.update(playbook)
        await self._playbooks.revoke_all_versions(playbook_id, now)
        await self._requests.withdraw_pending(playbook_id=playbook_id.value)
        await self._unit_of_work.commit()


class MovePlaybook:
    """Into another workspace, with everything that hangs off it: versions, links, IP rules,
    tags, pulls and runs are keyed by the playbook, so only one column changes (K19) - and the
    source's machine tokens let go of it.

    Manage in the source, because moving out is how a playbook stops being the source's to
    govern; edit in the target, because moving in is authoring there.

    What the source decided does not travel (FOUR_EYES_SPEC F10): a release of the analysis gate
    is dropped, and into a workspace with four-eyes the current version waits for one of that
    workspace's admins like any version minted there - an approval given in the source was
    somebody else's. A rejection is kept: a move does not wash it. A catalog listing was the
    source's admins' decision, so a move unlists (W13); the target's admins list it again.
    """

    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        insights: PlaybookInsights,
        machine_tokens: MachineTokenRepository,
        unit_of_work: UnitOfWork,
        policies: WorkspacePolicyRepository,
        version_policy: VersionPolicyRepository,
        activity: ActivityLog,
        requests: ChangeRequestRepository,
        approvals: ApprovalRepository,
        approval_requests: ApprovalRequests,
        listings: ListingRepository,
    ) -> None:
        self._listings = listings
        self._requests = requests
        self._approvals = approvals
        self._approval_requests = approval_requests
        self._policies = policies
        self._version_policy = version_policy
        self._activity = activity
        self._playbooks = playbooks
        self._versions = versions
        self._compiled = compiled
        self._insights = insights
        self._machine_tokens = machine_tokens
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, target: WorkspaceId
    ) -> PlaybookSummaryDTO:
        playbook = await self._playbooks.lock(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.MANAGE)
        assert_can(actor, target, Permission.EDIT)

        if target != playbook.workspace_id:
            # The target's denylist judges the version that would be served there (P10);
            # older versions meet it at pull.
            target_policy = await self._policies.get(target)
            refuse_violations(
                target_policy, await self._version_policy.payloads(playbook.current_version_id)
            )
            now = datetime.now(UTC)
            source = playbook.workspace_id
            await self._playbooks.move(playbook_id, target, now)
            await self._version_policy.remove_releases_of(playbook_id)
            if target_policy.four_eyes:
                await self._await_approval(playbook, target, actor, now)
            moved = {"playbook_id": str(playbook_id.value), "title": playbook.title.value}
            await self._activity.record(
                source, actor.user_id, Action.PLAYBOOK_MOVED_OUT, moved, now
            )
            await self._activity.record(target, actor.user_id, Action.PLAYBOOK_MOVED_IN, moved, now)
            # The source's tokens lose it now; moving it back must not quietly hand it to
            # them again (MACHINES_SPEC M5).
            await self._machine_tokens.unscope(playbook_id)
            await self._requests.withdraw_pending(playbook_id=playbook_id.value)
            await self._listings.unlist(playbook_id)
            if not target_policy.four_eyes:
                await self._approval_requests.release(
                    playbook_id=playbook_id, by=actor.user_id, at=now
                )
            await self._unit_of_work.commit()
            playbook.move_to(target, now)
        return await _summary(self._versions, self._compiled, self._insights, playbook)

    async def _await_approval(
        self, playbook: Playbook, target: WorkspaceId, actor: Principal, at: datetime
    ) -> None:
        version = await self._versions.get_current(playbook.id)
        if version is None:
            raise PlaybookNotFoundError
        decided = await self._approvals.get(version.id)
        if decided is not None and decided.state is ApprovalState.REJECTED:
            return
        await self._approval_requests.request(
            version,
            workspace_id=target,
            title=playbook.title.value,
            by=actor.user_id,
            at=at,
        )
