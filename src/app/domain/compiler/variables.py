"""Which variables a compiled script expects the target to provide (`GROUNDWORK_SPEC.md` R1-R3).

Every script runs under `set -u`, so an unset variable stops the run with a one-line error on
somebody's server - the only warning the owner gets today. This lists them beforehand.

Placeholders in `env` values are exact: that is the documented secrets mechanism. What an author's
`raw_shell` reads is a heuristic - a variable built dynamically will be missed - and it errs
towards silence: a lowercase name, one with a default (`${X:-y}`), one the script assigns and one
the shell or the OS always sets are all left out.
"""

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_PLACEHOLDER: Final = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# `$NAME` or `${NAME…`, upper-case only: lower-case names are, by overwhelming convention, the
# script's own locals.
_READ: Final = re.compile(r"\$(?:\{([A-Z][A-Z0-9_]*)([^}]*)\}|([A-Z][A-Z0-9_]*))")

# `${X:-y}`, `${X-y}`, `${X:=y}`, `${X=y}`, `${X:+y}`, `${X+y}`: each supplies a value or tolerates
# an unset one, so none of them stops a `set -u` run.
_TOLERATES_UNSET: Final = re.compile(r"^:?[-=+]")

_ASSIGNED: Final = re.compile(
    r"(?:^|[\s;&|(])(?:export\s+|local\s+|readonly\s+|declare\s+(?:-\w+\s+)*)?"
    r"([A-Z][A-Z0-9_]*)\+?="
)
_LOOP_OR_READ: Final = re.compile(
    r"\b(?:for\s+([A-Z][A-Z0-9_]*)\s+in|read(?:\s+-\w+)*((?:\s+[A-Z][A-Z0-9_]*)+))"
)

_QUOTED_HEREDOC: Final = re.compile(
    r"(?<!<)<<(?!<)-?[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\([A-Za-z_]\w*))"
)
_SINGLE_QUOTED: Final = re.compile(r"'[^']*'")
_COMMENT: Final = re.compile(r"(?:^|\s)#.*$")

PROVIDED_BY_THE_SYSTEM: Final = frozenset(
    {
        "BASH",
        "BASHPID",
        "BASH_SOURCE",
        "BASH_VERSION",
        "EUID",
        "FUNCNAME",
        "HOME",
        "HOSTNAME",
        "HOSTTYPE",
        "IFS",
        "LANG",
        "LINENO",
        "LOGNAME",
        "MACHTYPE",
        "OLDPWD",
        "OPTARG",
        "OPTIND",
        "OSTYPE",
        "PATH",
        "PIPESTATUS",
        "PPID",
        "PWD",
        "RANDOM",
        "SECONDS",
        "SHELL",
        "SHLVL",
        "UID",
        "USER",
    }
)


def _code_only(script: str) -> str:
    """The script minus what bash never expands: comments, single-quoted strings, and the bodies
    of heredocs whose delimiter is quoted."""
    kept: list[str] = []
    literal_until: list[str] = []
    for line in script.split("\n"):
        if literal_until:
            if line.lstrip("\t") == literal_until[0]:
                literal_until.pop(0)
            continue
        for match in _QUOTED_HEREDOC.finditer(line):
            literal_until.append(match.group(1) or match.group(2) or match.group(3))
        kept.append(_COMMENT.sub("", _SINGLE_QUOTED.sub("", line)))
    return "\n".join(kept)


def _read_by(script: str) -> set[str]:
    code = _code_only(script)
    assigned = {match.group(1) for match in _ASSIGNED.finditer(code)}
    for match in _LOOP_OR_READ.finditer(code):
        if match.group(1):
            assigned.add(match.group(1))
        if match.group(2):
            assigned.update(match.group(2).split())

    read: set[str] = set()
    for match in _READ.finditer(code):
        braced, rest, bare = match.groups()
        if braced is not None and _TOLERATES_UNSET.match(rest):
            continue
        read.add(braced or bare)
    return read - assigned - PROVIDED_BY_THE_SYSTEM


def required_variables(
    envs: Iterable[Mapping[str, str]],
    scripts: Iterable[str],
    templates: Iterable[str] = (),
) -> list[str]:
    """`envs` are the version's and every step's `env`, `scripts` every `raw_shell` body and
    `templates` every `template` content, whose placeholders are as exact as an env value's."""
    environments = list(envs)
    placeholders = {
        name
        for text in [*(value for env in environments for value in env.values()), *templates]
        for name in _PLACEHOLDER.findall(text)
    }
    exported = {key for env in environments for key in env}
    from_scripts = {name for script in scripts for name in _read_by(script)} - exported
    return sorted(placeholders | from_scripts)
