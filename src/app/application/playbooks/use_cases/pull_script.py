"""Serving a compiled script.

The order of the checks below is part of the contract, not an implementation detail.
Revocation is evaluated **before** anything that could answer "no such thing", because deleting
a playbook revokes every one of its versions and `/pull` is documented to answer 410 for a
revoked version. Resolving through a loader that filtered deleted playboots out first - as every
owner-facing read does - would make that 410 unreachable for the commonest cause of revocation
and tell the owner the link never existed instead.

The cost of that order is stated rather than hidden: a revoked **private** version answers 410,
which confirms it exists. The rule that a private playbook must not be confirmed is therefore
about a *live* one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final
from uuid import UUID

from src.app.application.common.policies.access_policy import PullContext, assert_can_pull
from src.app.core.errors.base import NotFoundError
from src.app.core.logging.logger import get_logger
from src.app.domain.playbooks.errors.playbook_errors import VersionNotFoundError
from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.domain.playbooks.repositories.machine_activity_repository import PullEvent
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.short_id import ShortId

if TYPE_CHECKING:
    from src.app.application.common.ports.pull_allowance import PullAllowance
    from src.app.application.common.ports.pull_audit import PullAudit
    from src.app.application.common.ports.pull_counter import PullCounter
    from src.app.application.common.ports.token_usage import TokenUsage
    from src.app.application.playbooks.services.pull_identity import (
        PresentedToken,
        PullIdentity,
    )
    from src.app.application.playbooks.services.pull_throttle import PullThrottle
    from src.app.application.playbooks.services.version_holds import Hold, VersionHolds
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.ip_rule_repository import IpRuleRepository
    from src.app.domain.playbooks.repositories.version_policy_repository import (
        VersionPolicyRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.ip_rule import NetworkRule
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository

logger = get_logger(__name__)

MAX_USER_AGENT: Final = 200


class ScriptRevokedError(Exception):
    """Not an `AppError`: `/pull` answers in plain text and never through the JSON envelope, so
    mapping this to a status belongs to its router rather than to the global handlers."""


class ScriptHeldError(Exception):
    """The workspace's policy holds this version (`POLICIES_SPEC.md` P4, P5). Raised only after
    the access check, so the reason reaches only somebody who could pull it (P7)."""

    def __init__(self, hold: Hold) -> None:
        super().__init__(hold.reason)
        self.hold = hold


class AwaitingApprovalError(Exception):
    """FOUR_EYES_SPEC F5: a 404 with a reason, after the access check."""


class VersionRejectedError(Exception):
    """FOUR_EYES_SPEC F5: never served, whatever the policy says now."""


class LinkExpiredError(Exception):
    pass


class LinkUsedUpError(Exception):
    pass


class LinkCounterUnavailableError(Exception):
    """A counted link whose counter could not be written is not served (P9): a limit that
    fails open is not a limit."""


class ScriptNotCompiledError(Exception):
    """A version minted before the gate existed. It was never checked, so it is never served -
    the owner republishes, and that is the only way it becomes servable."""


REFUSED: Final = (
    VersionNotFoundError,
    NotFoundError,
    ScriptRevokedError,
    AwaitingApprovalError,
    VersionRejectedError,
    LinkExpiredError,
    LinkUsedUpError,
    LinkCounterUnavailableError,
    ScriptHeldError,
    ScriptNotCompiledError,
)


@dataclass(frozen=True, slots=True)
class PulledScript:
    script: str
    content_hash: str
    pinned: bool
    version_id: VersionId


class PullScript:
    def __init__(
        self,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        rules: IpRuleRepository,
        throttle: PullThrottle,
        counter: PullCounter,
        identity: PullIdentity,
        workspaces: WorkspaceRepository,
        token_usage: TokenUsage,
        audit: PullAudit,
        policies: WorkspacePolicyRepository,
        version_policy: VersionPolicyRepository,
        holds: VersionHolds,
        allowance: PullAllowance,
        approvals: ApprovalRepository,
    ) -> None:
        self._approvals = approvals
        self._versions = versions
        self._compiled = compiled
        self._rules = rules
        self._throttle = throttle
        self._counter = counter
        self._identity = identity
        self._workspaces = workspaces
        self._token_usage = token_usage
        self._audit = audit
        self._policies = policies
        self._version_policy = version_policy
        self._holds = holds
        self._allowance = allowance

    async def execute(
        self,
        raw_id: str,
        *,
        client_ip: str | None,
        count: bool,
        bearer: str | None = None,
        user_agent: str | None = None,
        cached_hash: str | None = None,
    ) -> PulledScript:
        """`count` is the caller's to decide because only it knows the method: a GET is a run,
        a HEAD is somebody checking a link. A 304 still counts - it is a run from a cached copy -
        which is why this happens here and not after the router's ETag comparison.
        `cached_hash` is the content hash the client says it holds: matching the script's, the
        router answers 304 and the audit marks the pull cached."""
        await self._throttle.check(client_ip=client_ip)

        found, pinned = await self._resolve(raw_id)
        if found is None:
            raise VersionNotFoundError
        version, playbook = found
        four_eyes = (await self._policies.get(playbook.workspace_id)).four_eyes
        awaiting = False
        if not pinned:
            # The latest link stays on the newest version no approval blocks (F6).
            found, awaiting = await self._latest_servable(found, four_eyes=four_eyes)
            version, playbook = found

        # A deleted organisation is a revocation of everything in it (WORKSPACES_SPEC K14), and
        # answers the same 410 for the same reason a deleted playbook does.
        if (
            version.revoked_at is not None
            or await self._workspaces.get(playbook.workspace_id) is None
        ):
            raise ScriptRevokedError
        # Read on every pull and never cached: a rule takes effect on the next request. The
        # workspace's rules join the playbook's in one list (POLICIES_SPEC P1).
        rules: list[NetworkRule] = [
            *await self._rules.for_playbook(playbook.id),
            *await self._policies.ip_rules(playbook.workspace_id),
        ]
        presented = await self._identity.resolve(bearer, playbook, client_ip)
        assert_can_pull(
            PullContext(
                client_ip=client_ip, token_role=presented.role, machine_token=presented.machine
            ),
            playbook,
            rules,
        )

        await self._check_approval(version, four_eyes=four_eyes, awaiting=awaiting)
        compiled = await self._compiled.get(version.id)
        if compiled is None:
            raise ScriptNotCompiledError

        # After the access check, never before: only somebody who could pull it learns that
        # a link expired or that a policy holds it (POLICIES_SPEC P7).
        limits = await self._version_policy.limits(version.id)
        if limits.expired(datetime.now(UTC)):
            raise LinkExpiredError
        hold = await self._holds.hold_for(version.id, playbook.workspace_id)
        if hold is not None:
            raise ScriptHeldError(hold)
        if limits.counted:
            await self._spend(
                version, count=count, used_up=limits.pulls_used >= (limits.max_pulls or 0)
            )

        if count:
            await self._record(version)
            await self._audit_pull(
                version,
                presented,
                user_agent=user_agent,
                cached=cached_hash == compiled.content_hash,
            )
        if presented.token_hash is not None:
            await self._touch(presented.token_hash, machine=presented.machine)
        return PulledScript(
            script=compiled.script,
            content_hash=compiled.content_hash,
            pinned=pinned,
            version_id=version.id,
        )

    async def servable(self, version_id: VersionId, *, client_ip: str | None) -> bool:
        """Whether an anonymous pull from `client_ip` would be served this version now - every
        check of a `HEAD`, which spends and records nothing. The one predicate a read outside
        `/pull` asks before it hands over what `/pull` would refuse (fork, W9)."""
        try:
            await self.execute(str(version_id.value), client_ip=client_ip, count=False)
        except REFUSED:
            return False
        return True

    async def _latest_servable(
        self, found: tuple[PlaybookVersion, Playbook], *, four_eyes: bool
    ) -> tuple[tuple[PlaybookVersion, Playbook], bool]:
        """The pair to serve, and whether nothing servable exists yet. The playbook's current
        version is kept when nothing is, so the access check still runs against it."""
        version, playbook = found
        approval = await self._approvals.get(version.id)
        if approval is None or not approval.blocks(four_eyes=four_eyes):
            return found, False
        servable = await self._approvals.latest_servable(playbook.id, four_eyes=four_eyes)
        if servable is None:
            return found, True
        older = await self._versions.for_pull(servable)
        return (found, True) if older is None else (older, False)

    async def _check_approval(
        self, version: PlaybookVersion, *, four_eyes: bool, awaiting: bool
    ) -> None:
        if awaiting:
            raise AwaitingApprovalError
        approval = await self._approvals.get(version.id)
        if approval is None:
            return
        if approval.state is ApprovalState.REJECTED:
            raise VersionRejectedError
        if approval.blocks(four_eyes=four_eyes):
            raise AwaitingApprovalError

    async def _spend(self, version: PlaybookVersion, *, count: bool, used_up: bool) -> None:
        """A HEAD spends nothing and only reports what a GET would meet."""
        if not count:
            if used_up:
                raise LinkUsedUpError
            return
        try:
            spent = await self._allowance.spend(version.id)
        except Exception as exc:
            logger.warning("Could not spend a use of %s", version.id.value, exc_info=True)
            raise LinkCounterUnavailableError from exc
        if not spent:
            raise LinkUsedUpError

    async def _record(self, version: PlaybookVersion) -> None:
        """Fails open. A counter is a convenience for the owner and the script is what somebody
        is waiting on, so an outage of the one must never cost the other a response."""
        try:
            await self._counter.record(version.id, datetime.now(UTC))
        except Exception:
            logger.warning("Could not record a pull of %s", version.id.value, exc_info=True)

    async def _audit_pull(
        self,
        version: PlaybookVersion,
        presented: PresentedToken,
        *,
        user_agent: str | None,
        cached: bool,
    ) -> None:
        """Fails open, like the counter (M11)."""
        try:
            await self._audit.record(
                PullEvent(
                    playbook_id=version.playbook_id,
                    version_id=version.id,
                    origin=presented.origin,
                    user_agent=None if not user_agent else user_agent[:MAX_USER_AGENT],
                    cached=cached,
                    at=datetime.now(UTC),
                )
            )
        except Exception:
            logger.warning("Could not audit a pull of %s", version.id.value, exc_info=True)

    async def _touch(self, token_hash: str, *, machine: bool) -> None:
        """Fails open, like the counter (T8)."""
        try:
            await self._token_usage.touch(token_hash, datetime.now(UTC), machine=machine)
        except Exception:
            logger.warning("Could not stamp a token's last use", exc_info=True)

    async def _resolve(self, raw_id: str) -> tuple[tuple[PlaybookVersion, Playbook] | None, bool]:
        """A version id first, then a playbook id. Both are uuids from different tables, so a
        collision is not a practical concern; the order simply makes the pinned form - the one
        meant to be shared - cost one query.

        The playbook form is **opt-in**: it stays unresolvable until its owner turns it on,
        because a playbook id is a uuid7 and therefore carries its creation time, and because
        nobody who shared a pinned link agreed to a moving one.

        A short id resolves the same way, in the same order, and to the same pair: everything
        after this method is identical whichever form was asked for, so `/r/<short>` and
        `/pull/<short>` are never a weaker door than `/pull/<uuid>`.
        """
        short = ShortId.parse(raw_id)
        if short is not None:
            by_version = await self._versions.for_pull_by_short(short)
            if by_version is not None:
                return by_version, True
            return self._latest(await self._versions.current_for_pull_by_short(short)), False

        parsed = self._parse(raw_id)
        if parsed is None:
            return None, True

        by_version = await self._versions.for_pull(VersionId(parsed))
        if by_version is not None:
            return by_version, True
        return self._latest(await self._versions.current_for_pull(PlaybookId(parsed))), False

    @staticmethod
    def _latest(
        found: tuple[PlaybookVersion, Playbook] | None,
    ) -> tuple[PlaybookVersion, Playbook] | None:
        return None if found is None or not found[1].latest_link_enabled else found

    @staticmethod
    def _parse(raw_id: str) -> UUID | None:
        """Parsed here rather than by the framework. A `UUID`-typed path parameter makes FastAPI
        raise during parameter solving, before the handler runs, and the app-global handler for
        that answers JSON - which this endpoint must never do, because its client pipes the body
        into a shell.
        """
        try:
            return UUID(raw_id)
        except ValueError:
            return None
