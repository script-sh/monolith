"""The offline analyzer (`ANALYSIS_SPEC.md`): fixed rules over the payloads, never a guess.

It is the floor a model has to beat, and what local runs and the tests use.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

from src.app.application.common.ports.version_analyzer import (
    AnalysisAnswer,
    AnalyzerFinding,
    VersionAnalyzer,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.version_analyzer import AnalysisRequest

_SHELL_RULES: Final[tuple[tuple[re.Pattern[str], str, str, str], ...]] = (
    (
        re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(ba|z|da)?sh\b"),
        "high",
        "network",
        "Pipes a download straight into a shell: whatever that address serves at run time runs.",
    ),
    (
        re.compile(r"base64\s+(-d|--decode)[^\n]*\|\s*(ba)?sh\b|\beval\s+\"?\$\("),
        "high",
        "obfuscation",
        "Decodes or evaluates text at run time, so what runs is not what is written here.",
    ),
    (
        re.compile(r"\brm\s+-[a-zA-Z]*[rR][a-zA-Z]*f?\s+(--\s+)?/(etc|home|var|usr|boot)?/?(\s|$)"),
        "critical",
        "destructive",
        "Recursively deletes a system directory.",
    ),
    (
        re.compile(r"\bchmod\s+(-R\s+)?0?777\b"),
        "medium",
        "privilege",
        "Makes files writable by every user on the machine.",
    ),
    (
        re.compile(r"\bnc\b[^\n]*\s-e\s|/dev/tcp/"),
        "critical",
        "exfiltration",
        "Opens a raw network connection that can carry a shell or data off the machine.",
    ),
    (
        re.compile(r"\bufw\s+disable\b|\biptables\s+-F\b"),
        "high",
        "network",
        "Turns the firewall off.",
    ),
)
_PRIVILEGED_GROUPS: Final = frozenset({"sudo", "wheel", "docker", "root", "adm"})
_SSH_OPENINGS: Final = re.compile(r"^\s*(PermitRootLogin|PasswordAuthentication)\s+yes\b", re.M)
_SCORES: Final = {"info": 0, "low": 15, "medium": 40, "high": 70, "critical": 95}


def _text_of(step: dict[str, Any]) -> str:
    return " ".join(
        str(step.get(field, "")) for field in ("script", "content", "line", "command")
    ) + (" " + " ".join(step["argv"]) if isinstance(step.get("argv"), list) else "")


def _findings_for(index: int, step: dict[str, Any]) -> list[AnalyzerFinding]:
    found: list[AnalyzerFinding] = []
    text = _text_of(step)
    for pattern, severity, category, message in _SHELL_RULES:
        if pattern.search(text):
            found.append(AnalyzerFinding(index, severity, category, message))
    if step.get("module") in {"file", "line_in_file", "template"} and _SSH_OPENINGS.search(text):
        found.append(
            AnalyzerFinding(index, "high", "privilege", "Opens SSH to root or to password logins.")
        )
    if step.get("module") == "user" and _PRIVILEGED_GROUPS & set(step.get("groups") or ()):
        found.append(
            AnalyzerFinding(
                index, "medium", "privilege", "Adds a user to a group with administrative power."
            )
        )
    if step.get("module") == "cron" or (step.get("module") == "service" and step.get("enabled")):
        found.append(
            AnalyzerFinding(
                index, "info", "persistence", "Keeps running after this script finishes."
            )
        )
    if step.get("state") == "absent":
        found.append(
            AnalyzerFinding(index, "low", "destructive", "Removes something from the machine.")
        )
    return found


class FakeVersionAnalyzer(VersionAnalyzer):
    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return "offline-rules-v1"

    async def analyze(self, request: AnalysisRequest) -> AnalysisAnswer:
        findings = tuple(
            finding
            for index, step in enumerate(request.steps)
            for finding in _findings_for(index, step)
        )
        worst = max(
            (finding.severity for finding in findings), key=_SCORES.__getitem__, default="info"
        )
        concerns = sum(1 for finding in findings if finding.severity != "info")
        notes = len(findings) - concerns
        summary = (
            f"{concerns} thing(s) worth a second look in {len(request.steps)} step(s)."
            if concerns
            else f"Nothing in {len(request.steps)} step(s) matched a known risk."
        )
        if notes:
            summary += f" {notes} note(s) about what keeps running afterwards."
        return AnalysisAnswer(
            verdict=worst,
            risk_score=_SCORES[worst],
            summary=summary + " Checked by fixed offline rules, not a model.",
            findings=findings,
        )
