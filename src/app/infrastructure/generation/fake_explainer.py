"""The offline explainer (`EXPLAIN_SPEC.md`): one true sentence per step, read off its payload.

Everything it says follows from the payload, so it is the floor a model has to beat rather than a
stand-in that guesses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from src.app.application.common.ports.script_explainer import (
    ExplanationAnswer,
    ScriptExplainer,
    StepExplanation,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.script_explainer import ExplanationRequest


def _manager(targets: tuple[str, ...]) -> str:
    managers = dict.fromkeys("apk" if target == "alpine" else "apt" for target in targets)
    return " or ".join(managers)


def _sentence(step: dict[str, Any], targets: tuple[str, ...]) -> str:
    module = step.get("module")
    absent = step.get("state") == "absent"
    match module:
        case "package":
            verb = "Removes" if absent else "Installs"
            return f"{verb} the package {step['name']} with {_manager(targets)}."
        case "directory":
            if absent:
                return f"Removes the directory {step['path']} if it is empty."
            return f"Makes sure the directory {step['path']} exists with mode {step['mode']}."
        case "file" | "template":
            if absent:
                return f"Deletes the file {step['path']}."
            filled = ", filling in ${NAME} placeholders" if module == "template" else ""
            return f"Writes {step['path']} with fixed content{filled}."
        case "line_in_file":
            where = "from" if absent else "in"
            verb = "Removes" if absent else "Makes sure of"
            return f"{verb} the line “{step['line']}” {where} {step['path']}."
        case "service":
            parts = []
            if step.get("state") is not None:
                parts.append("starts" if step["state"] == "started" else "stops")
            if step.get("enabled") is not None:
                parts.append("enables it at boot" if step["enabled"] else "disables it at boot")
            action = " and ".join(parts) or "touches"
            return f"For the service {step['name']}: {action}."
        case "user":
            if absent:
                return f"Removes the user {step['name']}, keeping the home directory."
            return f"Makes sure the user {step['name']} exists."
        case "group":
            verb = "Removes" if absent else "Makes sure of"
            return f"{verb} the group {step['name']}."
        case "command":
            return f"Runs {' '.join(step['argv'])}."
        case "raw_shell":
            lines = [line for line in str(step["script"]).splitlines() if line.strip()]
            return f"Runs a hand-written shell script of {len(lines)} line(s)."
        case "download":
            return f"Downloads {step['url']} to {step['path']} and checks its sha256."
        case "sysctl":
            return f"Sets the kernel setting {step['key']} to {step['value']}."
        case "cron":
            return f"Schedules {step['command']} at {step['schedule']}."
        case "assert":
            return "Stops the run early unless the machine meets the stated preconditions."
        case _:
            return f"A {module} step."


def _caution(index: int, step: dict[str, Any]) -> str | None:
    number = index + 1
    module = step.get("module")
    if module == "raw_shell":
        return (
            f"Step {number} is a hand-written script: the checks prove it parses and passes "
            "shellcheck, not what it does. Read it."
        )
    if step.get("state") == "absent":
        return f"Step {number} removes something from the machine."
    if module == "service" and step.get("state") == "stopped":
        return f"Step {number} stops a service."
    if module == "download":
        return f"Step {number} fetches from {urlparse(str(step['url'])).hostname}."
    if module == "sysctl":
        return f"Step {number} changes a kernel setting."
    return None


class FakeScriptExplainer(ScriptExplainer):
    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return "fake"

    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        count = len(request.steps)
        cautions = [
            caution
            for index, step in enumerate(request.steps)
            if (caution := _caution(index, step)) is not None
        ]
        return ExplanationAnswer(
            summary=(
                f"{count} step(s) for {', '.join(request.targets)}. A typed step changes "
                "nothing when the machine already matches it. Written by the offline explainer, "
                "not a model."
            ),
            steps=tuple(
                StepExplanation(index, _sentence(step, request.targets))
                for index, step in enumerate(request.steps)
            ),
            cautions=tuple(cautions),
        )
