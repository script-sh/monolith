"""Assembling one version into one Bash script.

The output is a pure function of the arguments: no clock, no environment, no database, no
randomness and no iteration over an unordered collection. That is what lets the gate check exactly
the bytes that get stored, and what lets a pinned URL promise the same script forever - so the
header carries no generation time, and the prologue sorts its env keys rather than trusting a
mapping's insertion order.
"""

from typing import TYPE_CHECKING, Final

from src.app.domain.compiler._backends import APT_UPDATE, body_of, needs_index_refresh
from src.app.domain.compiler._context import merge, prologue_lines

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.playbooks.value_objects.os_target import OsTarget
    from src.app.domain.playbooks.value_objects.version_step import VersionStep
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.steps.payloads.modules import StepPayload

# Bumped by hand when the emitted text changes in any way. Stored beside every compiled script, so
# a row can always say which compiler produced it; a bump reaches new versions only, because an
# already-stored script is never rewritten.
COMPILER_VERSION: Final = 1

_INDENT: Final = "  "


def _header(version_id: VersionId, version_number: int, os_target: OsTarget) -> list[str]:
    return [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "",
        f"# script.sh - playbook version {version_number}",
        f"# version id: {version_id}",
        f"# target:     {os_target.value}",
        f"# compiler:   v{COMPILER_VERSION}",
        "#",
        "# Run at your own risk. This script was generated from a playbook and checked",
        "# mechanically; nothing here has been reviewed for intent. Read it before running it.",
        "# Secrets appear as ${NAME} and are resolved on this machine; an unset one stops",
        "# the run rather than continuing with an empty value.",
    ]


def subshell(payload: StepPayload, context: StepContext, os_target: OsTarget) -> str:
    """One step, isolated. The subshell stops a `cd` or an `export` leaking into the next step -
    which is all it does: it is not a sandbox and nothing here is a security boundary.
    """
    inner = [*prologue_lines(context), *body_of(payload, os_target).splitlines()]
    return "\n".join(["(", *(f"{_INDENT}{line}" if line else "" for line in inner), ")"])


def step_fragment(
    payload: StepPayload,
    version_context: StepContext,
    step_context: StepContext,
    os_target: OsTarget,
) -> str:
    """One step as the gate sees it: the subshell it will become, under the directives the
    assembled script runs it with. Checking a fragment without them would judge a shell nobody
    executes.
    """
    body = subshell(payload, merge(version_context, step_context), os_target)
    return f"set -euo pipefail\n{body}\n"


def compile_version(
    *,
    version_id: VersionId,
    version_number: int,
    os_target: OsTarget,
    version_context: StepContext,
    steps: Sequence[tuple[VersionStep, StepPayload]],
) -> str:
    """`steps` carries the payloads alongside the assembly rows because `VersionStep` does not:
    it references its step by hash across an aggregate boundary, which is the whole point of
    content addressing. The gate validates the payloads and hands them here, so this function
    reads no repository and stays pure.
    """
    ordered = sorted(steps, key=lambda pair: pair[0].index)
    payloads = [payload for _, payload in ordered]

    blocks = [
        subshell(payload, merge(version_context, step.context), os_target)
        for step, payload in ordered
    ]
    refresh = [APT_UPDATE] if needs_index_refresh(os_target, payloads) else []

    sections = [
        "\n".join(_header(version_id, version_number, os_target)),
        *refresh,
        *blocks,
    ]
    return "\n\n".join(sections) + "\n"
