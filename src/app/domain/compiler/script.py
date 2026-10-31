"""Assembling one version into one Bash script.

The output is a pure function of the arguments: no clock, no environment, no database, no
randomness and no iteration over an unordered collection. That is what lets the gate check exactly
the bytes that get stored, and what lets a pinned URL promise the same script forever - so the
header carries no generation time, and the prologue sorts its env keys rather than trusting a
mapping's insertion order.
"""

from shlex import quote
from typing import TYPE_CHECKING, Final

from src.app.domain.compiler._backends import (
    APT_UPDATE,
    UNCHECKED,
    body_of,
    label_of,
    literal,
    needs_index_refresh,
    uses_apt,
)
from src.app.domain.compiler._context import merge, prologue_lines
from src.app.domain.steps.payloads.modules import (
    CommandPayload,
    CronPayload,
    FilePayload,
    PackagePayload,
    RawShellPayload,
    TemplatePayload,
)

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
COMPILER_VERSION: Final = 7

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

    **User text is emitted byte for byte.** Only the lines this compiler writes are indented,
    and the body is split on `\n` alone. Both rules exist because the obvious implementations
    are wrong in ways that reach the target:

    - indenting a `raw_shell` body breaks a heredoc, whose terminator must start at column
      zero, and silently rewrites the contents of any multi-line string literal;
    - `str.splitlines()` also splits on U+2028, U+2029, \x85 and the vertical tab, none of
      which bash treats as a newline. A path or an argv element containing one would be
      emitted as two indented lines inside its quotes, so the step would act on a different
      path than the one stored - and the control-character check would never see the
      character, because by then it is gone.
    """
    body = body_of(payload, os_target)
    # `set -e` restated: the runner turns it off around each step to read the step's status
    # (DRIFT_SPEC D4), and a subshell inherits that. UNCHECKED comes before anything else, so a
    # check never even changes directory for a step it will not run.
    guard = [UNCHECKED] if isinstance(payload, RawShellPayload | CommandPayload) else []
    indented = [
        f"{_INDENT}{line}" if line else "" for line in ["set -e", *guard, *prologue_lines(context)]
    ]
    # A file's, template's or cron entry's content is a multi-line string literal, so indenting
    # its continuation lines would write the indentation into the file. Emitted at column zero.
    if isinstance(payload, RawShellPayload | FilePayload | TemplatePayload | CronPayload):
        lines = [*indented, *body.split("\n")]
    else:
        lines = [*indented, *(f"{_INDENT}{line}" if line else "" for line in body.split("\n"))]
    # `) </dev/null` and not a bare `)`. The delivery is `curl … | bash`, so the script is the
    # shell's standard input: a step that reads stdin - `cat`, an interactive prompt, `apk` on
    # a tty-less terminal - consumes the steps that follow and the run exits 0 having applied
    # half of what was asked for. Giving each subshell an empty stdin closes it.
    return "\n".join(["(", *lines, ") </dev/null"])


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


def _packages_function(os_target: OsTarget, payloads: Sequence[StepPayload]) -> str:
    """VULNERABILITIES_SPEC V1: the installed source package and version of each package this
    playbook installs, as `name=version,…`. Called only while sending a report, and never able to
    fail it: an absent package is simply left out."""
    names = list(
        dict.fromkeys(
            payload.name
            for payload in payloads
            if isinstance(payload, PackagePayload) and payload.state == "present"
        )
    )
    if not names:
        return "_packages() { :; }"
    listed = " ".join(quote(name) for name in names)
    if uses_apt(os_target):
        query = (
            f"dpkg-query -W -f='${{db:Status-Status}} ${{source:Package}}=${{source:Version}}\\n'"
            f" -- {listed} 2>/dev/null"
            ' | awk \'$1 == "installed" && !seen[$2]++ { printf "%s%s", (n++ ? "," : ""), $2 }\''
            " | sed 's/+/%2B/g'"
        )
    else:
        query = (
            f"apk list -I {listed} 2>/dev/null"
            ' | awk \'{ o = $3; gsub(/[{}]/, "", o); v = $1;'
            " if (match(v, /-[0-9][^-]*-r[0-9]+$/) && !seen[o]++)"
            ' printf "%s%s=%s", (n++ ? "," : ""), o, substr(v, RSTART + 1) }\''
        )
    return "\n".join(["_packages() {", f"  {query} || true", "}"])


def _report_prologue(version_id: VersionId, total: int) -> str:
    """The run report (`RUN_REPORT_SPEC.md`) and, when asked for, the run history
    (`RUN_HISTORY_SPEC.md`). Functions rather than a quoted trap body, so shellcheck sees their
    variables assigned. The trap runs on every exit; only a failure prints, naming the step that
    was running. With `SCRIPTSH_REPORT` set it also posts that outcome home - best effort, every
    failure swallowed, the script's own exit status untouched. `$SECONDS` rather than arithmetic:
    the gate's parser does not read `$(( ))`."""
    runs = f"${{SCRIPTSH_REPORT%/}}/pull/{version_id.value}/runs"
    return "\n".join(
        [
            "_send_report() {",
            '  _os=$(awk -F= \'$1 == "ID" { i = $2 } $1 == "VERSION_ID" { v = $2 } '
            "END { print i \"-\" v }' /etc/os-release | tr -cd 'a-z0-9.-')",
            f'  _url="{runs}?status=$1&step=$2&total={total}&exit=$3&seconds=$SECONDS&os=$_os'
            '&drifted=$_drifted&unchecked=$_unchecked&packages=$(_packages)"',
            "  if command -v curl >/dev/null 2>&1; then",
            '    if [ -n "${SCRIPTSH_TOKEN:-}" ]; then',
            '      curl -fsS -m 5 -o /dev/null -X POST -H "Authorization: Bearer $SCRIPTSH_TOKEN" '
            '"$_url"',
            "    else",
            '      curl -fsS -m 5 -o /dev/null -X POST "$_url"',
            "    fi",
            "  elif command -v wget >/dev/null 2>&1; then",
            '    if [ -n "${SCRIPTSH_TOKEN:-}" ]; then',
            "      wget -q -T 5 -O /dev/null --post-data= "
            '--header "Authorization: Bearer $SCRIPTSH_TOKEN" "$_url"',
            "    else",
            '      wget -q -T 5 -O /dev/null --post-data= "$_url"',
            "    fi",
            "  fi",
            "}",
            "",
            "_report() {",
            "  _status=$?",
            '  if [ -n "${_checked:-}" ]; then',
            '    if [ "$_status" -eq 0 ]; then _result=clean; else _result=drift; fi',
            "  else",
            '    if [ "$_status" -ne 0 ]; then',
            "      printf 'script.sh: stopped at step %s of %s (exit %s)\\n' "
            f'"${{_step:-0}}" {total} "$_status" >&2',
            "    fi",
            '    if [ "$_status" -eq 0 ]; then _result=ok; else _result=failed; fi',
            "  fi",
            '  if [ -n "${SCRIPTSH_REPORT:-}" ]; then',
            '    _send_report "$_result" "${_step:-0}" "$_status" >/dev/null 2>&1 || true',
            "  fi",
            "}",
            "trap _report EXIT",
            "",
            "# Each step's status, read with errexit off around the step and never through",
            "# `||`, which would switch errexit off inside the step itself.",
            "_settle() {",
            '  if [ "$1" -eq 0 ]; then',
            "    set -e",
            '  elif [ -n "${SCRIPTSH_CHECK:-}" ] && [ "$1" -eq 3 ]; then',
            '    _drifted="${_drifted}${_drifted:+,}${_step}"',
            f"    printf 'script.sh: [%s/%s] would change\\n' \"$_step\" {total} >&2",
            "    set -e",
            '  elif [ -n "${SCRIPTSH_CHECK:-}" ] && [ "$1" -eq 4 ]; then',
            '    _unchecked="${_unchecked}${_unchecked:+,}${_step}"',
            "    printf 'script.sh: [%s/%s] not checked: it runs a command\\n' "
            f'"$_step" {total} >&2',
            "    set -e",
            "  else",
            '    exit "$1"',
            "  fi",
            "}",
        ]
    )


def _check_summary(total: int) -> str:
    """DRIFT_SPEC D5: a check ends here, 0 when nothing would change and 3 when something would."""
    return "\n".join(
        [
            'if [ -n "${SCRIPTSH_CHECK:-}" ]; then',
            "  _checked=1",
            "  printf 'script.sh: checked %s steps; would change: %s; not checked: %s\\n' "
            f'{total} "${{_drifted:-none}}" "${{_unchecked:-none}}" >&2',
            '  if [ -n "$_drifted" ]; then exit 3; fi',
            "  exit 0",
            "fi",
        ]
    )


def _announce(index: int, total: int, payload: StepPayload) -> str:
    return (
        f"_step={index}\n"
        f"printf 'script.sh: [%s/%s] %s\\n' {index} {total} {literal(label_of(payload))} >&2"
    )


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

    total = len(ordered)
    blocks = [
        f"{_announce(position, total, payload)}\n"
        "set +e\n"
        f"{subshell(payload, merge(version_context, step.context), os_target)}\n"
        '_settle "$?"'
        for position, (step, payload) in enumerate(ordered, start=1)
    ]
    refresh = (
        [f'if [ -z "${{SCRIPTSH_CHECK:-}}" ]; then {APT_UPDATE}; fi']
        if needs_index_refresh(os_target, payloads)
        else []
    )

    # Progress goes to stderr, so stdout stays whatever the steps themselves print.
    sections = [
        "\n".join(_header(version_id, version_number, os_target)),
        '_drifted=""\n_unchecked=""',
        _packages_function(os_target, payloads),
        _report_prologue(version_id, total),
        *refresh,
        *blocks,
        _check_summary(total),
        f"printf 'script.sh: done, %s steps\\n' {total} >&2",
    ]
    return "\n\n".join(sections) + "\n"
