"""A deterministic stand-in for a model (`GENERATION_SPEC.md`, the fake adapter).

For local runs without a key and for the tests. It recognises a fixed vocabulary and turns
everything else into a note - it never guesses. With feedback it drops the steps the findings
name, so the repair loop runs end to end.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.app.application.common.ports.step_generator import GeneratorAnswer, StepGenerator

if TYPE_CHECKING:
    from src.app.application.common.ports.step_generator import GenerationRequest


@dataclass(frozen=True, slots=True)
class _Software:
    apt: str
    apk: str | None
    service: str | None = None
    service_apk: str | None = None
    title: str = ""


_SOFTWARE: Final[dict[str, _Software]] = {
    "nginx": _Software("nginx", "nginx", "nginx", title="Nginx"),
    "docker": _Software("docker.io", "docker", "docker", title="Docker"),
    "postgres": _Software("postgresql", "postgresql", "postgresql", title="PostgreSQL"),
    "redis": _Software("redis-server", "redis", "redis-server", "redis", title="Redis"),
    "fail2ban": _Software("fail2ban", "fail2ban", "fail2ban", title="fail2ban"),
    "ufw": _Software("ufw", None, title="ufw"),
    "git": _Software("git", "git", title="git"),
    "curl": _Software("curl", "curl", title="curl"),
    "htop": _Software("htop", "htop", title="htop"),
    "python": _Software("python3", "python3", title="Python"),
    "cron": _Software("cron", None, "cron", title="cron"),
}
_WORD: Final = re.compile(r"[a-z0-9][a-z0-9._+-]*")
_USER: Final = re.compile(r"\buser\s+([a-z_][a-z0-9_-]{0,31})\b")
_DIRECTORY: Final = re.compile(r"\b(?:directory|dir|folder)\s+(/[A-Za-z0-9._/-]+)")
_PORT: Final = re.compile(r"\bports?\s+((?:\d{1,5}(?:\s*(?:,|and)\s*)?)+)")
_FINDING_INDEX: Final = re.compile(r"^steps\.(\d+)\b")


class FakeStepGenerator(StepGenerator):
    @property
    def available(self) -> bool:
        return True

    async def generate(self, request: GenerationRequest) -> GeneratorAnswer:
        text = request.description.lower()
        if "refuse" in text:
            return GeneratorAnswer(refusal="The fake generator refuses on request.")
        if "malformed" in text:
            return GeneratorAnswer(title="Malformed", steps=({"module": "teleport"},))
        if request.feedback:
            return _repaired(request)

        apk = "alpine" in request.targets
        apt = any(target != "alpine" for target in request.targets)
        steps: list[dict[str, Any]] = [dict(step) for step in request.current_steps]
        notes: list[str] = []
        titles: list[str] = []
        words = set(_WORD.findall(text))
        where = ", ".join(request.targets)

        for keyword, software in _SOFTWARE.items():
            if not any(word.startswith(keyword) for word in words):
                continue
            if (apt and software.apt is None) or (apk and software.apk is None):
                notes.append(f"{software.title} is not packaged for all of {where}; left out.")
                continue
            titles.append(software.title)
            primary = software.apt if apt else software.apk
            package: dict[str, Any] = {"module": "package", "name": primary, "state": "present"}
            if apt and apk and software.apk != software.apt:
                package["names"] = {"apk": software.apk}
            steps.append(package)
            services = {software.service} if apt else set()
            if apk:
                services.add(software.service_apk or software.service)
            if len(services) > 1:
                notes.append(
                    f"{software.title}'s service has a different name on each target; left out."
                )
                continue
            service = next(iter(services), None)
            if service is not None:
                steps.append(
                    {"module": "service", "name": service, "state": "started", "enabled": True}
                )

        for name in _USER.findall(text):
            steps.append({"module": "user", "name": name, "shell": "/bin/sh"})
        for path in _DIRECTORY.findall(request.description):
            steps.append({"module": "directory", "path": path.rstrip("/") or "/"})
        ports = [p for match in _PORT.findall(text) for p in re.findall(r"\d{1,5}", match)]
        if ports and "ufw" in words and not apk:
            # raw_shell, not command: ufw is not on the command module's allowlist.
            rules = "".join(f"ufw allow {port}/tcp\n" for port in ports)
            steps.append({"module": "raw_shell", "script": f"{rules}ufw --force enable\n"})
            if "22" not in ports:
                notes.append("Port 22 is not opened for you; add it if you connect over SSH.")

        if len(steps) == len(request.current_steps):
            notes.append("Nothing in the description matched what the offline generator knows.")
        elif not request.current_steps:
            steps.insert(0, {"module": "assert", "min_free_mb": 512})
        notes.append("Written by the offline generator, not a model.")
        return GeneratorAnswer(
            title=" + ".join(titles) or "Generated playbook", steps=tuple(steps), notes=tuple(notes)
        )


def _repaired(request: GenerationRequest) -> GeneratorAnswer:
    blamed = {
        int(match.group(1))
        for finding in request.feedback
        if (match := _FINDING_INDEX.match(finding.field)) is not None
    }
    kept = tuple(step for index, step in enumerate(request.previous_steps) if index not in blamed)
    return GeneratorAnswer(
        title="Generated playbook",
        steps=kept,
        notes=(f"Dropped {len(blamed)} step(s) that did not pass the checks.",),
    )
