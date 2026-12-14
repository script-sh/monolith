"""The blocking deterministic gate.

Nothing is published until this passes, and what it checks is the text that will be stored - not
an approximation of it. The checks run cheapest and most attributable first, and they **collect**
rather than stop at the first failure, so one round trip tells the owner everything that is wrong.

A failure here refuses the whole publish: no version row, no compiled script, `current_version_id`
unmoved. The alternative - minting a version that cannot be served - would put unservable rows in
a table of immutable facts and make `version_number` count failures.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import TYPE_CHECKING, Final

import bashlex
from pydantic import TypeAdapter

from src.app.application.common.ports.script_checker import (
    ScriptChecker,
    ScriptCheckerBusyError,
    ScriptCheckerUnavailableError,
    ScriptFinding,
)
from src.app.core.errors.base import FieldError
from src.app.domain.compiler import COMPILER_VERSION, compile_version, step_fragment
from src.app.domain.playbooks.entities.compiled_script import CompiledScript
from src.app.domain.playbooks.errors.gate_errors import (
    GateBusyError,
    GateFailedError,
    GateUnavailableError,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import Family, OsTarget, Targets
from src.app.domain.steps.allowlist import ALLOWED_BINARIES, ALLOWLIST_VERSION
from src.app.domain.steps.payloads.modules import (
    AssertPayload,
    CommandPayload,
    PackagePayload,
    RawShellPayload,
    StepPayload,
    TemplatePayload,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.value_objects.version_step import VersionStep
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.steps.services.step_factory import CanonicalStep

# Excluded after measuring, not by guesswork. The platform's secrets model guarantees references
# to variables assigned outside the script, and SC2154 cannot tell such a reference from a typo -
# it fires on a lowercase `${db_password}` and stays quiet on `${DB_PASSWORD}`, so a difference in
# case would decide whether a legitimate playbook can be published. The typo case is not left
# unguarded: `set -u` turns an unset variable into a named error that stops the run, which is a
# louder signal than a refusal that would also block the legitimate case.
SUPPRESSED_CHECKS: Final = ("SC2154",)

# Covers both suppression lists - the global one above and the assembly-scoped one below - so a
# stored `gate_version` can never name a check set the row was not actually judged against.
SUPPRESSIONS_VERSION: Final = 2

_SEVERITY: Final = "info"

# Debian is stricter than the payload's deliberately permissive superset: no underscore, and at
# least two characters. Alpine gets its own check rather than relying on the payload regex: that
# one is anchored with `$`, which in Python also matches before a trailing newline, so
# `nginx\n` is storable and would reach `apk add` as a name no index contains.
_DEBIAN_PACKAGE: Final = re.compile(r"[a-z0-9][a-z0-9+.-]+")
_ALPINE_PACKAGE: Final = re.compile(r"[a-z0-9][a-z0-9+._-]*")

# The env value is the one operand emitted inside double quotes, because a ${NAME} secret has to
# expand on the target. Inside double quotes four characters are dangerous - `$`, a backtick, a
# backslash and the quote itself - and `clean_text` rejects none of them, so `` `id` `` and
# `"; id; "` are storable today. A whole-value match is the only shape that closes this: a search
# for bad substrings would miss the backtick, which contains no `$` at all.
_ENV_VALUE: Final = re.compile(r"(?:[^$`\"\\]|\$\{[A-Za-z_][A-Za-z0-9_]*\})*")

# \n and \t are the only control characters an emitted fragment may contain. An argv element can
# carry ESC today (`reject_unencodable` permits every C0 byte but NUL), which would let a script
# repaint the terminal of whoever reads it before running it.
_FORBIDDEN_CONTROL: Final = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

# A shellcheck directive in a user script turns the check off for that script - `# shellcheck
# disable=all` is enough - and the stored gate_version would then attest to a check that never
# ran. Blocking shellcheck is the only thing that makes raw_shell safe to accept at all, so the
# directive is refused rather than honoured.
#
# Matched **anywhere**, not at the start of a line. shellcheck honours a directive after any
# command boundary - `true; # shellcheck disable=all` and `if true; then # shellcheck …` both
# work - so an anchored pattern is evaded by typing two extra characters. Being coarse also
# avoids a worse failure: a precise rule would have to enumerate the directive keywords and
# would go stale the day the tool gains one. The cost is refusing a comment that merely talks
# about shellcheck, which the message tells the author how to resolve.
_SHELLCHECK_DIRECTIVE: Final = re.compile(r"#[ \t]*shellcheck\b")

_ASSEMBLY: Final = "assembly"

# bashlex costs about 7 microseconds a byte (4.9 s for 700 KB, measured), so the size of what it is
# shown is the bound on how long one publish can occupy a worker thread. A single-file playbook of
# a quarter of a megabyte is already far past anything a person writes.
MAX_SCRIPT_BYTES: Final = 256 * 1024

# Dropped from the **assembly** only, where both are false by construction rather than by
# measurement of a corner case. Every step is emitted inside its own `( … )` so that one step's
# `cd` or `export` cannot leak into the next, and the version's context is therefore re-applied
# in each of those subshells. Reading the whole script, shellcheck sees the same name assigned
# in one subshell and again in another and reports that the change will be lost - which is
# exactly the isolation the compiler exists to produce, not a defect in it.
#
# Narrow on purpose. These codes stay live on a single step's fragment, where a subshell inside
# somebody's own `raw_shell` really can swallow an assignment they meant to keep; excluding them
# at the shellcheck invocation, the way `SUPPRESSED_CHECKS` is, would lose that. The filter is
# applied to findings rather than to the command line for the same reason.
_ASSEMBLY_SUPPRESSED: Final = ("SC2030", "SC2031")


# A heredoc operator: `<<` not followed by a third `<` (a here-string), an optional `-`, and a
# delimiter that may be quoted with single or double quotes or escaped with a backslash.
_HEREDOC: Final = re.compile(
    r"(?<!<)<<(?!<)(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][A-Za-z0-9_]*))"
)


def _heredocs_outside_quotes(
    line: str, quote: str | None
) -> tuple[list[re.Match[str]], str | None]:
    """The heredoc operators on one line that bash would act on, and the quoting state the line
    ends in. A `<<` inside single or double quotes is text - and a multi-line quoted string, such
    as a `file` step's content or a step label, carries its state onto the next line."""
    found: list[re.Match[str]] = []
    index = 0
    while index < len(line):
        char = line[index]
        if quote == "'":
            if char == "'":
                quote = None
        elif quote == '"':
            if char == "\\":
                index += 1
            elif char == '"':
                quote = None
        elif char == "\\":
            index += 1
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t;&|("):
            break
        elif char == "<" and (operator := _HEREDOC.match(line, index)) is not None:
            found.append(operator)
            index = operator.end()
            continue
        index += 1
    return found, quote


def bashlex_view(script: str) -> str:
    """The script as bashlex is shown it: every heredoc replaced by a redirect from `/dev/null`,
    its body and terminator removed (`GROUNDWORK_SPEC.md` H1-H3).

    bashlex cannot parse a heredoc inside a subshell at all - quoted delimiter or not - and every
    step is compiled inside `( … )`, so until this view no heredoc of any kind got through the
    gate while shellcheck accepted it and bash ran it. To the parser a redirect is a redirect, so
    the command around it is still checked. Only this copy changes: shellcheck and storage see the
    real script, which is what keeps a misread here from ever letting unchecked text through.

    Quote-aware, across lines: a `<<'EOF'` inside a quoted string is text to bash, and treating it
    as an operator swallowed the lines after it - which the run report's step labels, quoting a
    script's first line, did on the first try.
    """
    out: list[str] = []
    pending: list[tuple[str, bool]] = []
    quote: str | None = None
    for line in script.split("\n"):
        if pending:
            delimiter, strip_tabs = pending[0]
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                pending.pop(0)
            continue
        operators, quote = _heredocs_outside_quotes(line, quote)
        rewritten = line
        for match in reversed(operators):
            delimiter = match.group(2) or match.group(3) or match.group(4)
            pending.insert(0, (delimiter, match.group(1) == "-"))
            rewritten = f"{rewritten[: match.start()]}</dev/null{rewritten[match.end() :]}"
        out.append(rewritten)
    return "\n".join(out)


def gate_version(checker_version: str) -> str:
    return (
        f"shellcheck={checker_version};"
        f"severity={_SEVERITY};"
        f"suppressed={'+'.join(SUPPRESSED_CHECKS) or 'none'};"
        f"assembly_suppressed={'+'.join(_ASSEMBLY_SUPPRESSED) or 'none'}@{SUPPRESSIONS_VERSION};"
        f"allowlist@{ALLOWLIST_VERSION}"
    )


_RESERVED_ENV: Final = frozenset(
    {
        "PATH",
        "IFS",
        "ENV",
        "BASH_ENV",
        "SHELLOPTS",
        "BASHOPTS",
        "PS4",
        "PROMPT_COMMAND",
        "GLOBIGNORE",
        "CDPATH",
    }
)
_RESERVED_PLACEHOLDER: Final = re.compile(r"\$\{SCRIPTSH_[A-Za-z0-9_]*\}")


def _reserved_env_name(name: str) -> bool:
    return name in _RESERVED_ENV or name.startswith(
        ("SCRIPTSH_", "_", "LD_", "BASH_FUNC_", "DYLD_")
    )


def _env_findings(prefix: str, context: StepContext) -> Iterable[FieldError]:
    for name, value in (context.env or {}).items():
        if _reserved_env_name(name):
            yield FieldError(
                field=f"{prefix}.env.{name}",
                code="context_name_reserved",
                message=(
                    f"{name} is reserved: the script and the shell rely on it, so a step may "
                    "not set it."
                ),
            )
        if _RESERVED_PLACEHOLDER.search(value):
            yield FieldError(
                field=f"{prefix}.env.{name}",
                code="placeholder_reserved",
                message="${SCRIPTSH_...} names belong to script.sh and are never a variable.",
            )
        if _ENV_VALUE.fullmatch(value) is None:
            yield FieldError(
                field=f"{prefix}.env.{name}",
                code="context_value_invalid",
                message=(
                    "An environment value may contain ${NAME} placeholders and no other "
                    "dollar sign, backtick, backslash or double quote."
                ),
            )


def _context_findings(prefix: str, context: StepContext) -> list[FieldError]:
    findings = list(_env_findings(prefix, context))
    if context.run_as is not None:
        findings.append(
            FieldError(
                field=f"{prefix}.run_as",
                code="context_not_supported",
                message="Running a step as another user is not supported yet.",
            )
        )
    return findings


_MANAGER_COMMANDS: Final = {
    "apt": Family.APT,
    "apt-get": Family.APT,
    "apt-cache": Family.APT,
    "dpkg": Family.APT,
    "dpkg-query": Family.APT,
    "apk": Family.APK,
}
_NAMED_DIFFERENTLY: Final[dict[Family, dict[str, str | None]]] = {
    Family.APK: {
        "docker.io": "docker",
        "python3-pip": "py3-pip",
        "python3-venv": "python3",
        "build-essential": "build-base",
        "openssh-server": "openssh",
        "openssh-client": "openssh-client-default",
        "libssl-dev": "openssl-dev",
        "default-jre": "openjdk21-jre",
        "dnsutils": "bind-tools",
        "iputils-ping": "iputils",
        "mariadb-server": "mariadb",
        "redis-server": "redis",
        "golang-go": "go",
        "cron": "dcron",
        "locales": "musl-locales",
        "xz-utils": "xz",
        "software-properties-common": None,
        "apt-transport-https": None,
        "docker-compose-plugin": "docker-cli-compose",
        "docker-ce": "docker",
    },
    Family.APT: {
        "py3-pip": "python3-pip",
        "build-base": "build-essential",
        "bind-tools": "dnsutils",
        "openssl-dev": "libssl-dev",
        "docker-cli-compose": "docker-compose-plugin",
        "dcron": "cron",
        "musl-locales": "locales",
    },
}


def _family_findings(index: int, payload: StepPayload, targets: Targets) -> list[FieldError]:
    findings: list[FieldError] = []
    if isinstance(payload, AssertPayload):
        for command in payload.commands or []:
            owner = _MANAGER_COMMANDS.get(command)
            missing = sorted(family.value for family in targets.families if family is not owner)
            if owner is not None and missing:
                findings.append(
                    FieldError(
                        field=f"steps.{index}.commands",
                        code="assert_command_unavailable",
                        message=(
                            f"{command!r} exists only on {owner.value} systems, and this "
                            f"version also runs on {', '.join(missing)}, where the check "
                            "would always stop the run. Remove it or narrow the targets."
                        ),
                    )
                )
    if isinstance(payload, PackagePayload) and payload.state in ("present", "latest"):
        for family in targets.families:
            if payload.names is not None and getattr(payload.names, family.value) is not None:
                continue
            known = _NAMED_DIFFERENTLY[family]
            if payload.name not in known or known[payload.name] == payload.name:
                continue
            there = known[payload.name]
            advice = (
                f"it is {there!r} there: set names.{family.value}"
                if there is not None
                else "it does not exist there: narrow the targets"
            )
            findings.append(
                FieldError(
                    field=f"steps.{index}.name",
                    code="package_name_differs",
                    message=(
                        f"{payload.name!r} is not a package on {family.value} systems; {advice}."
                    ),
                )
            )
    return findings


def _payload_findings(index: int, payload: StepPayload, targets: Targets) -> list[FieldError]:
    findings: list[FieldError] = _family_findings(index, payload, targets)

    if isinstance(payload, PackagePayload):
        for target in targets.values:
            rule = _ALPINE_PACKAGE if target is OsTarget.ALPINE else _DEBIAN_PACKAGE
            name = payload.name_for(target.family)
            if rule.fullmatch(name) is None:
                field = "name" if name == payload.name else f"names.{target.family.value}"
                findings.append(
                    FieldError(
                        field=f"steps.{index}.{field}",
                        code="package_name_invalid",
                        message=f"({target.value}) {name!r} is not a valid package name there.",
                    )
                )
        for listed in [] if payload.names is None else payload.names.listed():
            if Family(listed) not in targets.families:
                findings.append(
                    FieldError(
                        field=f"steps.{index}.names.{listed}",
                        code="package_name_unused",
                        message=f"No target of this version uses {listed}.",
                    )
                )

    if isinstance(payload, TemplatePayload) and _RESERVED_PLACEHOLDER.search(payload.content):
        findings.append(
            FieldError(
                field=f"steps.{index}.content",
                code="placeholder_reserved",
                message="${SCRIPTSH_...} names belong to script.sh and are never a variable.",
            )
        )

    if isinstance(payload, RawShellPayload) and _SHELLCHECK_DIRECTIVE.search(payload.script):
        findings.append(
            FieldError(
                field=f"steps.{index}.script",
                code="script_directive_not_allowed",
                message=(
                    "A shellcheck directive would switch off the check this script is "
                    "accepted on. Remove it and fix what it was silencing."
                ),
            )
        )

    if isinstance(payload, CommandPayload):
        program = payload.argv[0]
        # A slash is refused before any matching, never normalised to a basename: `/bin/systemctl`
        # would otherwise pass a basename check while naming a binary nobody vetted.
        if "/" in program or program not in ALLOWED_BINARIES:
            findings.append(
                FieldError(
                    field=f"steps.{index}.argv.0",
                    code="command_not_allowed",
                    message=f"{program!r} is not one of the programs a command step may run.",
                )
            )

    return findings


_PAYLOADS: Final = TypeAdapter[StepPayload](StepPayload)


def _parse_shell(script: str) -> None:
    bashlex.parse(bashlex_view(script))


class PublishGate:
    def __init__(self, checker: ScriptChecker) -> None:
        self._checker = checker

    async def preview(
        self,
        *,
        targets: Targets,
        version_context: StepContext,
        version_steps: Sequence[VersionStep],
        canonical: Sequence[CanonicalStep],
    ) -> tuple[str, list[StepPayload]]:
        """The same checks as `verify`, on the same canonical documents, for a version that does
        not exist (`GROUNDWORK_SPEC.md` V3-V4). The header carries the nil id and number 0."""
        payloads = [_PAYLOADS.validate_python(dict(step.document)) for step in canonical]
        script, _ = await self.compile_and_check(
            version_id=VersionId(uuid.UUID(int=0)),
            version_number=0,
            targets=targets,
            version_context=version_context,
            steps=list(zip(version_steps, payloads, strict=True)),
        )
        return script, payloads

    async def verify(
        self, version: PlaybookVersion, canonical: Sequence[CanonicalStep]
    ) -> CompiledScript:
        """The whole gate for one version, from stored documents to the bytes that will be
        served.

        Validating each canonical document back into its module model is the first check and
        also what produces the payloads the compiler needs - `VersionStep` carries only a hash,
        because the step lives across an aggregate boundary. A document that fails here is a
        deployment defect rather than user input, since the ingest path already validated it, so
        it raises loudly instead of becoming a finding somebody is asked to fix.
        """
        payloads = [_PAYLOADS.validate_python(dict(step.document)) for step in canonical]
        script, stamp = await self.compile_and_check(
            version_id=version.id,
            version_number=version.version_number,
            targets=version.targets,
            version_context=version.context,
            steps=list(zip(version.steps, payloads, strict=True)),
        )
        return CompiledScript.build(
            version_id=version.id,
            script=script,
            compiler_version=COMPILER_VERSION,
            gate_version=stamp,
        )

    async def compile_and_check(
        self,
        *,
        version_id: VersionId,
        version_number: int,
        targets: Targets,
        version_context: StepContext,
        steps: Sequence[tuple[VersionStep, StepPayload]],
    ) -> tuple[str, str]:
        """The compiled script and the `gate_version` that judged it.

        Raises `GateFailedError` when the input is at fault and `GateUnavailableError` when the
        checker is - two different answers, because only one of them is the caller's doing.
        """
        ordered = sorted(steps, key=lambda pair: pair[0].index)

        findings = self._static_findings(targets, version_context, ordered)
        if findings:
            raise GateFailedError(findings)

        script = compile_version(
            version_id=version_id,
            version_number=version_number,
            targets=targets,
            version_context=version_context,
            steps=ordered,
        )

        if len(script.encode()) > MAX_SCRIPT_BYTES:
            raise GateFailedError(
                [
                    FieldError(
                        field="steps",
                        code="compiled_script_too_large",
                        message=f"The compiled script exceeds {MAX_SCRIPT_BYTES // 1024} KiB.",
                    )
                ]
            )

        findings = self._emitted_findings(targets, version_context, ordered)
        findings.extend(await self._checked_findings(script, targets, version_context, ordered))
        if findings:
            raise GateFailedError(findings)

        return script, gate_version(await self._version())

    def _static_findings(
        self,
        targets: Targets,
        version_context: StepContext,
        ordered: Sequence[tuple[VersionStep, StepPayload]],
    ) -> list[FieldError]:
        findings = _context_findings("context", version_context)
        for step, payload in ordered:
            findings.extend(_payload_findings(step.index, payload, targets))
            findings.extend(_context_findings(f"steps.{step.index}.context", step.context))
        return findings

    def _emitted_findings(
        self,
        targets: Targets,
        version_context: StepContext,
        ordered: Sequence[tuple[VersionStep, StepPayload]],
    ) -> list[FieldError]:
        findings: list[FieldError] = []
        for step, payload in ordered:
            fragment = self._fragment(targets, version_context, step, payload)
            if _FORBIDDEN_CONTROL.search(fragment):
                findings.append(
                    FieldError(
                        field=f"steps.{step.index}",
                        code="step_check_failed",
                        message="This step would emit a control character into the script.",
                    )
                )
        return findings

    async def _checked_findings(
        self,
        script: str,
        targets: Targets,
        version_context: StepContext,
        ordered: Sequence[tuple[VersionStep, StepPayload]],
    ) -> list[FieldError]:
        try:
            # CPU-bound and pure Python: on the loop it would stall every other request of this
            # worker, /pull included, for as long as the parse takes.
            await asyncio.to_thread(_parse_shell, script)
        except Exception as cause:
            return [
                FieldError(
                    field="steps",
                    code="compiled_script_invalid",
                    message=f"The compiled script does not parse: {cause}",
                )
            ]

        fragments = {
            f"steps.{step.index}": self._fragment(targets, version_context, step, payload)
            for step, payload in ordered
        }
        fragments[_ASSEMBLY] = script

        try:
            found = await self._checker.check(fragments)
        except ScriptCheckerBusyError as cause:
            raise GateBusyError from cause
        except ScriptCheckerUnavailableError as cause:
            raise GateUnavailableError from cause

        authored = frozenset(
            f"steps.{step.index}"
            for step, payload in ordered
            if isinstance(payload, RawShellPayload)
        )
        return [
            self._as_field_error(finding, authored)
            for finding in found
            if not (finding.label == _ASSEMBLY and finding.code in _ASSEMBLY_SUPPRESSED)
        ]

    @staticmethod
    def _fragment(
        targets: Targets,
        version_context: StepContext,
        step: VersionStep,
        payload: StepPayload,
    ) -> str:
        return step_fragment(payload, version_context, step.context, targets)

    @staticmethod
    def _as_field_error(finding: ScriptFinding, authored: frozenset[str]) -> FieldError:
        """A finding in a script the user wrote is theirs to fix and names the field they wrote.
        A finding in a fragment this compiler generated is **ours** - it is surfaced rather than
        hidden, under a different code, because telling an owner to fix our output would be a
        lie.
        """
        if finding.label == _ASSEMBLY:
            return FieldError(
                field="steps",
                code="compiled_script_invalid",
                message=f"{finding.code}: {finding.message}",
            )
        if finding.label in authored:
            return FieldError(
                field=f"{finding.label}.script",
                code="script_check_failed",
                message=f"{finding.code}: {finding.message}",
            )
        return FieldError(
            field=finding.label,
            code="step_check_failed",
            message=f"{finding.code}: {finding.message}",
        )

    async def _version(self) -> str:
        try:
            return await self._checker.version()
        except ScriptCheckerUnavailableError as cause:
            raise GateUnavailableError from cause
