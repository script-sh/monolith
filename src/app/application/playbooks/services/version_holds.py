"""Whether the workspace's policy holds a version back from `/pull` (`POLICIES_SPEC.md` P4-P6).

One place answers it, for `/pull` and for the owner API that explains a hold, so the page that
says "held" and the link that refuses can never disagree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.app.core.errors.base import FieldError
from src.app.domain.playbooks.errors.gate_errors import PolicyViolationError
from src.app.domain.playbooks.value_objects.analysis import AnalysisStatus

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from typing import Any

    from src.app.domain.playbooks.repositories.analysis_repository import AnalysisRepository
    from src.app.domain.playbooks.repositories.version_policy_repository import (
        Release,
        VersionPolicyRepository,
    )
    from src.app.domain.playbooks.value_objects.analysis import Severity
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.workspaces.policy import (
        Violation,
        WorkspacePolicy,
        WorkspacePolicyRepository,
    )
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(frozen=True, slots=True)
class Hold:
    """`reason` is `policy` (the denylist) or `analysis` (the review's verdict). A version held
    by both reports the denylist: no release lifts that one."""

    reason: str
    violations: list[Violation] = field(default_factory=list)
    verdict: Severity | None = None


@dataclass(frozen=True, slots=True)
class HoldState:
    hold: Hold | None
    release: Release | None
    analysis_hold: bool


def refuse_violations(
    policy: WorkspacePolicy, steps: Iterable[tuple[int, Mapping[str, Any]]]
) -> None:
    """P3, P10: the denylist refuses at mint and on a move, in the gate's field shape."""
    violations = policy.violations(steps)
    if violations:
        raise PolicyViolationError(
            [
                FieldError(
                    field=violation.field,
                    code="policy_denied",
                    message=f"This organisation does not allow {violation.rule.kind.value} "
                    f"{violation.rule.value!r}.",
                )
                for violation in violations
            ]
        )


class VersionHolds:
    def __init__(
        self,
        policies: WorkspacePolicyRepository,
        version_policy: VersionPolicyRepository,
        analyses: AnalysisRepository,
    ) -> None:
        self._policies = policies
        self._version_policy = version_policy
        self._analyses = analyses

    async def hold_for(self, version_id: VersionId, workspace_id: WorkspaceId) -> Hold | None:
        return (await self.state(version_id, workspace_id)).hold

    async def state(self, version_id: VersionId, workspace_id: WorkspaceId) -> HoldState:
        """Reads only what the policy needs: no denylist, no payload query; the gate off, no
        analysis read (P4)."""
        policy = await self._policies.get(workspace_id)
        if policy.denylist:
            violations = policy.violations(await self._version_policy.payloads(version_id))
            if violations:
                return HoldState(Hold("policy", violations=violations), None, analysis_hold=False)

        verdict = await self._completed_verdict(version_id, policy)
        if not policy.holds(verdict):
            return HoldState(None, None, analysis_hold=False)
        release = await self._version_policy.release(version_id)
        hold = None if release is not None else Hold("analysis", verdict=verdict)
        return HoldState(hold, release, analysis_hold=True)

    async def _completed_verdict(
        self, version_id: VersionId, policy: WorkspacePolicy
    ) -> Severity | None:
        if not policy.holds_anything:
            return None
        analysis = await self._analyses.get(version_id)
        if analysis is None or analysis.status is not AnalysisStatus.COMPLETED:
            return None
        return analysis.verdict
