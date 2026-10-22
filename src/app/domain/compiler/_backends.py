"""One step's body, for one target. The text here runs as root on somebody else's machine.

Two rules shape every line below.

**Guard before act, in `if` form and never with `&&`.** A trailing `guard && action` returns
non-zero whenever the guard is false, and under `set -e` that aborts the run on the *happy* path -
the likeliest way to write an idempotency guard that kills the script it was meant to protect.

**Every operand is `shlex.quote`d.** The payload validators are deliberately permissive: a path
only has to be absolute with no empty, `.` or `..` segment, so `/tmp/x;id`, `/etc/$(id)` and
`/etc/a b` are all storable today. Quoting - not the `--` guard, which only stops an operand being
read as an option - is what makes them inert.
"""

from shlex import quote

from src.app.domain.playbooks.value_objects.os_target import OsTarget
from src.app.domain.steps.payloads.modules import (
    CommandPayload,
    DirectoryPayload,
    PackagePayload,
    RawShellPayload,
    StepPayload,
)

_APT_TARGETS = frozenset({OsTarget.UBUNTU, OsTarget.DEBIAN})

# Refreshing the index is not free and not always wanted, so it is emitted once above every
# subshell and only when the version installs something. Its failure is swallowed: a transient
# mirror error should not abort a run that would have succeeded from cache, and if the package
# genuinely is not there, the install that follows fails loudly on its own.
APT_UPDATE = (
    "DEBIAN_FRONTEND=noninteractive apt-get update"
    " || echo 'script.sh: package index not refreshed' >&2"
)


def uses_apt(os_target: OsTarget) -> bool:
    return os_target in _APT_TARGETS


def needs_index_refresh(os_target: OsTarget, payloads: list[StepPayload]) -> bool:
    return uses_apt(os_target) and any(isinstance(p, PackagePayload) for p in payloads)


def _package(payload: PackagePayload, os_target: OsTarget) -> str:
    name = quote(payload.name)
    if uses_apt(os_target):
        # Not `dpkg -s`: for a package removed but not purged it exits 0 and reports
        # `deinstall ok config-files`, so a guard built on it skips the install for a package
        # that is not installed - the step then reports success having changed nothing.
        installed = (
            f"dpkg-query -W -f='${{db:Status-Status}}' -- {name} 2>/dev/null | grep -qx installed"
        )
        install = f"DEBIAN_FRONTEND=noninteractive apt-get install -y -- {name}"
        remove = f"DEBIAN_FRONTEND=noninteractive apt-get remove -y -- {name}"
    else:
        # Matched on output rather than exit code: apk-tools has not been consistent about the
        # latter across versions, while the former is empty when absent and the name when present.
        installed = f"apk info -e -- {name} | grep -q ."
        install = f"apk add -- {name}"
        remove = f"apk del -- {name}"

    if payload.state == "present":
        return f"if ! {installed}; then {install}; fi"
    return f"if {installed}; then {remove}; fi"


def _directory(payload: DirectoryPayload) -> str:
    path = quote(payload.path)
    if payload.state == "present":
        # `install -d` is idempotent by itself and re-applies mode and owner, so this is the one
        # form in the table with no guard in front of it.
        owner = [] if payload.owner is None else ["-o", quote(payload.owner)]
        return " ".join(["install", "-d", "-m", quote(payload.mode), *owner, "--", path])
    # `rmdir`, never `rm -rf`: somebody who wrote "this directory should not exist" did not write
    # "delete whatever is inside it", and a non-empty directory failing the step is the safer
    # reading of a path that arrived as JSON.
    return f"if [ -d {path} ]; then rmdir -- {path}; fi"


def _command(payload: CommandPayload) -> str:
    # No `--`: most allowlisted binaries do not accept one, and `ip -- addr` simply fails. What
    # protects this line is the allowlist on argv[0] plus the quoting of every element.
    return " ".join(quote(argument) for argument in payload.argv)


def body_of(payload: StepPayload, os_target: OsTarget) -> str:
    match payload:
        case PackagePayload():
            return _package(payload, os_target)
        case DirectoryPayload():
            return _directory(payload)
        case CommandPayload():
            return _command(payload)
        case RawShellPayload():
            return payload.script
