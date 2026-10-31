"""What a workspace lets its playbooks do, decided without a database (`POLICIES_SPEC.md`).

Pure on purpose, like `ip_rule.py`: the same decision runs at mint, at pull and on a move, and it
is tested as a table.
"""

from __future__ import annotations

import posixpath
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.playbooks.value_objects.analysis import Severity
from src.app.domain.steps.value_objects.module_name import ModuleName
from src.app.domain.workspaces.errors import InvalidPolicyError

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.ip_rule import IpAddress, IpNetwork, IpRuleMode
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_DENY_RULES: Final = 100
MAX_DENY_VALUE: Final = 128
MAX_WORKSPACE_IP_RULES: Final = 50


class DenyKind(StrEnum):
    MODULE = "module"
    PACKAGE = "package"
    COMMAND = "command"


class AnalysisGate(StrEnum):
    OFF = "off"
    HIGH = "high"
    CRITICAL = "critical"


_GATE_FLOOR: Final = {AnalysisGate.HIGH: Severity.HIGH, AnalysisGate.CRITICAL: Severity.CRITICAL}
_SEVERITY_ORDER: Final = list(Severity)


@dataclass(frozen=True, slots=True)
class DenyRule:
    kind: DenyKind
    value: str

    @classmethod
    def parse(cls, kind: str, value: str) -> DenyRule:
        try:
            parsed = DenyKind(kind)
        except ValueError as exc:
            raise InvalidPolicyError(f"{kind!r} is not a kind of rule.") from exc
        text = value.strip()
        if not text or len(text) > MAX_DENY_VALUE or "/" in text or any(c.isspace() for c in text):
            raise InvalidPolicyError(f"{value!r} is not a module, package or program name.")
        # A misspelt module would ban nothing and look like a ban; packages and programs are
        # open-ended, so only this kind can be checked.
        if parsed is DenyKind.MODULE and text not in {module.value for module in ModuleName}:
            raise InvalidPolicyError(f"{text!r} is not a step module.")
        return cls(parsed, text)


@dataclass(frozen=True, slots=True)
class Violation:
    """One step against one rule, in the gate's field shape so the editor can point at it."""

    step_index: int
    field: str
    rule: DenyRule


@dataclass(frozen=True, slots=True)
class WorkspacePolicy:
    denylist: tuple[DenyRule, ...] = ()
    analysis_gate: AnalysisGate = AnalysisGate.OFF
    # FOUR_EYES_SPEC F1: every new version waits for a second admin.
    four_eyes: bool = False

    @classmethod
    def build(
        cls, denylist: Iterable[DenyRule], analysis_gate: str, *, four_eyes: bool = False
    ) -> WorkspacePolicy:
        rules = tuple(dict.fromkeys(denylist))
        if len(rules) > MAX_DENY_RULES:
            raise InvalidPolicyError(f"A denylist holds at most {MAX_DENY_RULES} entries.")
        try:
            gate = AnalysisGate(analysis_gate)
        except ValueError as exc:
            raise InvalidPolicyError(f"{analysis_gate!r} is not an analysis gate.") from exc
        return cls(rules, gate, four_eyes)

    def violations(self, steps: Iterable[tuple[int, Mapping[str, Any]]]) -> list[Violation]:
        """`steps` are (index, payload document). Documents rather than models, so a pull can
        judge a stored version without validating every payload again."""
        found: list[Violation] = []
        for index, document in steps:
            for rule in self.denylist:
                field_name = _offending_field(rule, index, document)
                if field_name is not None:
                    found.append(Violation(index, field_name, rule))
        return found

    @property
    def holds_anything(self) -> bool:
        return self.analysis_gate is not AnalysisGate.OFF

    def holds(self, verdict: Severity | None) -> bool:
        """P5: only a completed review's verdict counts, and only at or above the threshold."""
        if self.analysis_gate is AnalysisGate.OFF or verdict is None:
            return False
        floor = _GATE_FLOOR[self.analysis_gate]
        return _SEVERITY_ORDER.index(verdict) >= _SEVERITY_ORDER.index(floor)


def _offending_field(rule: DenyRule, index: int, document: Mapping[str, Any]) -> str | None:
    module = document.get("module")
    if rule.kind is DenyKind.MODULE:
        return f"steps.{index}" if module == rule.value else None
    if rule.kind is DenyKind.PACKAGE:
        installs = module == "package" and document.get("state", "present") == "present"
        if not installs:
            return None
        if document.get("name") == rule.value:
            return f"steps.{index}.name"
        names = document.get("names")
        if isinstance(names, Mapping):
            for family, name in sorted(names.items()):
                if name == rule.value:
                    return f"steps.{index}.names.{family}"
        return None
    argv = document.get("argv")
    if module == "command" and isinstance(argv, list) and argv:
        program = posixpath.basename(str(argv[0]))
        return f"steps.{index}.argv.0" if program == rule.value else None
    return None


@dataclass(frozen=True, slots=True)
class WorkspaceIpRule:
    workspace_id: WorkspaceId
    mode: IpRuleMode
    network: IpNetwork
    id: int | None = None
    created_at: datetime | None = None

    def matches(self, address: IpAddress) -> bool:
        return address.version == self.network.version and address in self.network


class WorkspacePolicyRepository(ABC):
    @abstractmethod
    async def get(self, workspace_id: WorkspaceId) -> WorkspacePolicy:
        """The default (empty, gate off) when nothing was ever saved."""

    @abstractmethod
    async def save(self, workspace_id: WorkspaceId, policy: WorkspacePolicy) -> None: ...

    @abstractmethod
    async def ip_rules(self, workspace_id: WorkspaceId) -> list[WorkspaceIpRule]:
        """Oldest first. Read on every pull, uncached."""

    @abstractmethod
    async def add_ip_rule(self, rule: WorkspaceIpRule) -> WorkspaceIpRule:
        """Raises `IpRuleExistsError` for a duplicate `(mode, network)` in the workspace."""

    @abstractmethod
    async def remove_ip_rule(
        self, workspace_id: WorkspaceId, rule_id: int
    ) -> WorkspaceIpRule | None: ...
