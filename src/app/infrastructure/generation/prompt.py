"""What every model-backed adapter sends: the rules, the catalog and the envelope schema.

Built from `CATALOG` rather than written by hand (`GENERATION_SPEC.md` D13), so a module added
there is generatable without touching this file.
"""

from __future__ import annotations

import json
from functools import cache
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from src.app.domain.steps.catalog import CATALOG
from src.app.domain.steps.payloads.modules import StepPayload

if TYPE_CHECKING:
    from src.app.application.common.ports.script_explainer import ExplanationRequest
    from src.app.application.common.ports.step_generator import GenerationRequest

_RULES = """\
You write server setup playbooks for script.sh. A playbook is an ordered list of typed steps;
the platform compiles them into an idempotent Bash script for one target OS and checks it with
shellcheck before anyone can run it.

Answer with one JSON object: {"title": str, "notes": [str], "steps": [step], "refusal": null}.

Rules:
- Prefer a typed module to raw_shell. Use raw_shell only when no module expresses the action,
  and keep each raw_shell script short, idempotent and shellcheck-clean.
- Package names are those of the target's package manager: apt on ubuntu and debian, apk on
  alpine.
- Never put a secret value in a step. Write ${NAME} in template content or raw_shell and say in
  a note that NAME must be exported before running.
- Put an assert step first when the playbook needs an architecture, a command or disk space.
- Never invent a sha256. If you do not know a download's checksum, leave the download out and
  say so in a note.
- If the request asks for something you will not help with, set "refusal" to one sentence and
  return no steps.
- When a current playbook is given, return the whole revised list, not only the changes.
- Notes are short sentences for the person who asked: assumptions, things left out, what to
  check after running.

Modules:
"""


@cache
def system_prompt() -> str:
    lines = [_RULES]
    for info in CATALOG:
        lines.append(f"- {info.name.value}: {info.summary}")
        lines.append(f"  example: {json.dumps(info.example, sort_keys=True)}")
    return "\n".join(lines)


def user_prompt(request: GenerationRequest) -> str:
    parts = [f"Target OS: {request.os_target}", "", "Request:", request.description]
    if request.current_steps:
        parts += ["", "Current playbook:", json.dumps(list(request.current_steps), indent=1)]
    if request.feedback:
        parts += [
            "",
            "Your previous answer was rejected. Fix these problems and answer again in full:",
            *(f"- {finding.field}: {finding.message}" for finding in request.feedback),
            "",
            "Previous steps:",
            json.dumps(list(request.previous_steps), indent=1, default=str),
        ]
    return "\n".join(parts)


@cache
def answer_schema() -> dict[str, Any]:
    step = TypeAdapter(StepPayload).json_schema(ref_template="#/$defs/{model}")
    definitions = step.pop("$defs", {})
    return {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "notes": {"type": "array", "items": {"type": "string"}},
            "steps": {"type": "array", "items": step},
            "refusal": {"type": ["string", "null"]},
        },
        "required": ["title", "notes", "steps", "refusal"],
        "additionalProperties": False,
        "$defs": definitions,
    }


_EXPLAIN_RULES = """\
You explain a server playbook to the person who owns it, before they run it. A playbook is an
ordered list of typed steps that script.sh compiles into a Bash script for one target OS. Typed
steps change nothing when the machine already matches them; command and raw_shell steps run
every time.

Answer with one JSON object:
{"summary": str, "steps": [{"index": int, "text": str}], "cautions": [str], "refusal": null}.

- summary: two or three plain sentences on what the machine looks like afterwards.
- steps: one short sentence per step, by its index. Say what it does, not how it is compiled.
- cautions: only what deserves a second look before running - anything that deletes, stops,
  opens network access, fetches from the internet, changes the kernel, or a raw_shell script
  that does something its author may not expect. Name the step number (index + 1). Empty if
  nothing does.
- Never invent behaviour a step does not have.

Modules:
"""


@cache
def explain_system_prompt() -> str:
    lines = [_EXPLAIN_RULES]
    lines += [f"- {info.name.value}: {info.summary}" for info in CATALOG]
    return "\n".join(lines)


def explain_user_prompt(request: ExplanationRequest) -> str:
    indexed = [{"index": index, **step} for index, step in enumerate(request.steps)]
    parts = [f"Target OS: {request.os_target}"]
    if request.context:
        parts += ["Context shared by every step:", json.dumps(request.context, sort_keys=True)]
    parts += ["Steps:", json.dumps(indexed, indent=1)]
    return "\n".join(parts)


@cache
def explanation_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"index": {"type": "integer"}, "text": {"type": "string"}},
                    "required": ["index", "text"],
                    "additionalProperties": False,
                },
            },
            "cautions": {"type": "array", "items": {"type": "string"}},
            "refusal": {"type": ["string", "null"]},
        },
        "required": ["summary", "steps", "cautions", "refusal"],
        "additionalProperties": False,
    }
