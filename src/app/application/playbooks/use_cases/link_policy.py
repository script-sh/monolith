"""A version's link limits and whether the workspace policy holds it (`POLICIES_SPEC.md` P5-P9).

These are about one link, so they hang off the version; the decisions they report are the ones
`/pull` makes, read through the same `VersionHolds`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.core.errors.base import ConflictError
from src.app.domain.playbooks.errors.playbook_errors import VersionNotFoundError
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.version_holds import VersionHolds
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.repositories.version_policy_repository import (
        VersionPolicyRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.playbooks.value_objects.link_limits import LinkLimits
    from src.app.domain.workspaces.activity import ActivityLog


class NotHeldError(ConflictError):
    code = "not_held"

    def __init__(self) -> None:
        super().__init__("This version is not held by the safety review gate.")


@dataclass(frozen=True, slots=True)
class LimitsDTO:
    expires_at: datetime | None
    max_pulls: int | None
    pulls_used: int


@dataclass(frozen=True, slots=True)
class HoldDTO:
    held: bool
    reason: str | None
    rules: list[tuple[int, str, str]]
    verdict: str | None
    releasable: bool
    released_by: str | None
    released_at: datetime | None


def _limits_dto(limits: LinkLimits) -> LimitsDTO:
    return LimitsDTO(
        expires_at=limits.expires_at, max_pulls=limits.max_pulls, pulls_used=limits.pulls_used
    )


async def _playbook_of(
    versions: VersionRepository, actor: Principal, version_id: VersionId, permission: Permission
) -> Playbook:
    found = await versions.get_with_playbook(version_id)
    if found is None:
        raise VersionNotFoundError
    _, playbook = found
    assert_can(actor, playbook.workspace_id, permission)
    return playbook


class GetLimits:
    def __init__(
        self, versions: VersionRepository, version_policy: VersionPolicyRepository
    ) -> None:
        self._versions = versions
        self._version_policy = version_policy

    async def execute(self, actor: Principal, version_id: VersionId) -> LimitsDTO:
        await _playbook_of(self._versions, actor, version_id, Permission.VIEW)
        return _limits_dto(await self._version_policy.limits(version_id))


class SetLimits:
    """Edit, like minting: whoever may publish a link may shorten its life."""

    def __init__(
        self,
        versions: VersionRepository,
        version_policy: VersionPolicyRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._versions = versions
        self._version_policy = version_policy
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self,
        actor: Principal,
        version_id: VersionId,
        *,
        expires_at: datetime | None,
        max_pulls: int | None,
    ) -> LimitsDTO:
        playbook = await _playbook_of(self._versions, actor, version_id, Permission.EDIT)
        now = datetime.now(UTC)
        current = await self._version_policy.limits(version_id)
        tightened = current.tightened(expires_at=expires_at, max_pulls=max_pulls, now=now)
        await self._version_policy.save_limits(version_id, tightened)
        await self._activity.record(
            playbook.workspace_id,
            actor.user_id,
            Action.LINK_LIMITS_SET,
            {
                "version_id": str(version_id.value),
                "playbook_id": str(playbook.id.value),
                "expires_at": None
                if tightened.expires_at is None
                else tightened.expires_at.isoformat(),
                "max_pulls": tightened.max_pulls,
            },
            now,
        )
        await self._unit_of_work.commit()
        return _limits_dto(tightened)


class GetHold:
    def __init__(self, versions: VersionRepository, holds: VersionHolds) -> None:
        self._versions = versions
        self._holds = holds

    async def execute(self, actor: Principal, version_id: VersionId) -> HoldDTO:
        playbook = await _playbook_of(self._versions, actor, version_id, Permission.VIEW)
        state = await self._holds.state(version_id, playbook.workspace_id)
        hold = state.hold
        return HoldDTO(
            held=hold is not None,
            reason=None if hold is None else hold.reason,
            rules=[]
            if hold is None
            else [
                (violation.step_index, violation.rule.kind.value, violation.rule.value)
                for violation in hold.violations
            ],
            verdict=None if hold is None or hold.verdict is None else hold.verdict.value,
            releasable=state.analysis_hold and state.release is None,
            released_by=None if state.release is None else state.release.released_by,
            released_at=None if state.release is None else state.release.released_at,
        )


class ReleaseVersion:
    """P6: lifts the analysis gate for one version. The denylist has no override - changing it
    is the override."""

    def __init__(
        self,
        versions: VersionRepository,
        version_policy: VersionPolicyRepository,
        holds: VersionHolds,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._versions = versions
        self._version_policy = version_policy
        self._holds = holds
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, version_id: VersionId) -> None:
        playbook = await _playbook_of(self._versions, actor, version_id, Permission.MANAGE)
        state = await self._holds.state(version_id, playbook.workspace_id)
        if not state.analysis_hold or state.release is not None:
            raise NotHeldError
        now = datetime.now(UTC)
        await self._version_policy.add_release(version_id, actor.user_id, now)
        await self._activity.record(
            playbook.workspace_id,
            actor.user_id,
            Action.VERSION_RELEASED,
            {"version_id": str(version_id.value), "playbook_id": str(playbook.id.value)},
            now,
        )
        await self._unit_of_work.commit()


class WithdrawRelease:
    def __init__(
        self,
        versions: VersionRepository,
        version_policy: VersionPolicyRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._versions = versions
        self._version_policy = version_policy
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, version_id: VersionId) -> None:
        playbook = await _playbook_of(self._versions, actor, version_id, Permission.MANAGE)
        if await self._version_policy.remove_release(version_id):
            await self._activity.record(
                playbook.workspace_id,
                actor.user_id,
                Action.VERSION_RELEASE_WITHDRAWN,
                {"version_id": str(version_id.value), "playbook_id": str(playbook.id.value)},
                datetime.now(UTC),
            )
            await self._unit_of_work.commit()
