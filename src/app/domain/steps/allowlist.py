"""Which binaries a `command` step may name.

A frozen constant rather than a table, because a gate verdict has to be reproducible from the
code that produced it: a database-backed list could narrow after a row was stamped, and the stamp
would then attest to a check that no longer passes.

The bar for membership is that the binary offers no documented way to run another program.
`find` is the instructive exclusion - it reads as diagnostic and is not one, because `-exec` is a
shell and `-delete` is an unbounded `rm`. `ip` was on this list and came off for the same reason:
`ip netns exec NAME COMMAND` runs anything. Readmitting either means an argument denylist, which
is a larger feature than a name check.

Two entries are in with their eyes open. `sysctl -w` writes kernel parameters and can degrade a
host; that is configuration rather than execution, and it is the only way to express a routine
hardening step. `service` resolves its first argument against a directory, so a crafted name can
reach a script outside it - acceptable only because the name is `shlex.quote`d and the step still
cannot name an interpreter.

**This list is not a security boundary, and nothing here should be read as one.** `raw_shell`
accepts arbitrary scripts on the strength of a blocking `shellcheck`, so an allowlist that leaked
would not be the first way to run something unexpected. It exists to keep `command` a narrow,
reviewable thing rather than a second shell.
"""

from typing import Final

# Bumped by hand in the same commit that changes the set below. It is one of the three components
# of `gate_version`, so without it a stored row could not say which list it was judged against.
ALLOWLIST_VERSION: Final = 2

ALLOWED_BINARIES: Final = frozenset(
    {
        "hostname",
        "ldconfig",
        "service",
        "ss",
        "sysctl",
        "systemctl",
        "update-ca-certificates",
    }
)
