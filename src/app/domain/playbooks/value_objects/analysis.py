"""An advisory judgement of what a version means to do (`ANALYSIS_SPEC.md`).

Advisory by construction: nothing in publishing or pulling imports this module.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.steps.services.canonical_json import JsonValue, canonical_json_bytes

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from src.app.domain.playbooks.value_objects.identifiers import VersionId

MAX_ATTEMPTS: Final = 3


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)


class Category(StrEnum):
    DESTRUCTIVE = "destructive"
    EXFILTRATION = "exfiltration"
    OBFUSCATION = "obfuscation"
    PRIVILEGE = "privilege"
    PERSISTENCE = "persistence"
    NETWORK = "network"
    OTHER = "other"


class AnalysisStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class AnalysisFinding:
    step_index: int | None
    severity: Severity
    category: Category
    message: str


def verdict_of(proposed: Severity, findings: Iterable[AnalysisFinding]) -> Severity:
    """V8: never below the worst finding, whatever the analyzer proposed."""
    return max([proposed, *(finding.severity for finding in findings)], key=lambda s: s.rank)


def content_key(
    os_target: str, context: Mapping[str, Any], steps: Sequence[tuple[str, Mapping[str, Any]]]
) -> str:
    """V5: what decides whether two versions describe the same thing - the target, the shared
    context and the ordered step hashes with their own contexts. The version's id and number are
    not part of it, which is the point."""
    document: JsonValue = {
        "os_target": os_target,
        "context": dict(context),
        "steps": [{"hash": step_hash, "context": dict(ctx)} for step_hash, ctx in steps],
    }
    return hashlib.sha256(canonical_json_bytes(document)).hexdigest()


@dataclass(slots=True)
class VersionAnalysis:
    version_id: VersionId
    status: AnalysisStatus
    content_key: str
    attempts: int = 0
    analyzer: str | None = None
    verdict: Severity | None = None
    risk_score: int | None = None
    summary: str | None = None
    findings: tuple[AnalysisFinding, ...] = ()

    def complete(
        self,
        *,
        analyzer: str,
        verdict: Severity,
        risk_score: int,
        summary: str,
        findings: tuple[AnalysisFinding, ...],
    ) -> None:
        self.status = AnalysisStatus.COMPLETED
        self.analyzer = analyzer
        self.verdict = verdict_of(verdict, findings)
        self.risk_score = max(0, min(100, risk_score))
        self.summary = summary
        self.findings = findings

    def attempt_failed(self) -> None:
        self.attempts += 1
        self.status = (
            AnalysisStatus.FAILED if self.attempts >= MAX_ATTEMPTS else AnalysisStatus.PENDING
        )

    def skip(self) -> None:
        self.status = AnalysisStatus.SKIPPED

    def reopen(self) -> None:
        self.status = AnalysisStatus.PENDING
        self.attempts = 0
