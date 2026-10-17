"""Which binaries a `command` step may name.

A frozen constant rather than a table, because a gate verdict has to be reproducible from the
code that produced it: a database-backed list could narrow after a row was stamped, and the stamp
would then attest to a check that no longer passes.

The bar for membership is that the binary cannot execute arbitrary code. `find` is the instructive
exclusion - it reads as diagnostic and is not one, because `-exec` is a shell and `-delete` is an
unbounded `rm`. Readmitting it means an argument denylist, which is a larger feature than a name
check. `sysctl` is in with its eyes open: `-w` writes kernel parameters and can degrade a host, but
that is configuration rather than execution, and it is the only way to express a routine hardening
step.
"""

from typing import Final

# Bumped by hand in the same commit that changes the set below. It is one of the three components
# of `gate_version`, so without it a stored row could not say which list it was judged against.
ALLOWLIST_VERSION: Final = 1

ALLOWED_BINARIES: Final = frozenset(
    {
        "hostname",
        "ip",
        "ldconfig",
        "service",
        "ss",
        "sysctl",
        "systemctl",
        "update-ca-certificates",
    }
)
