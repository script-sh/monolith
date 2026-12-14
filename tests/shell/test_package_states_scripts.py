"""`latest`, `purged`, a pinned `version` and `restarted`/`reloaded`, executed on the images they
target (`MACHINE_INSIGHT_PLAN.md` 6.4). A package that is behind is made so by writing an older
version into the package database, since no image keeps an old one in its repository."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from tests.shell.test_compiled_scripts import (
    ALPINE,
    DEBIAN,
    PACKAGE_TIMEOUT_SECONDS,
    UBUNTU,
    Box,
    box,
    compile_steps,
)
from tests.shell.test_drift_check_scripts import CHECK
from tests.shell.test_module_library_scripts import (
    _RC_SERVICE_STUB,
    _SYSTEMCTL_STUB,
    install_stub,
)
from tests.shell.test_module_library_two_scripts import step

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.shell

__all__ = ["box"]

APT = [(UBUNTU, OsTarget.UBUNTU), (DEBIAN, OsTarget.DEBIAN)]
EVERY = [*APT, (ALPINE, OsTarget.ALPINE)]
PACKAGE = "jq"
FAKE_CHECKSUM = "Q1AAAAAAAAAAAAAAAAAAAAAAAAAAA="


def script(os_target: OsTarget, **fields: object) -> str:
    return compile_steps(
        step(module="package", name=PACKAGE, **fields), targets=Targets.of([os_target])
    )


def make_behind(target: Box, os_target: OsTarget) -> None:
    if os_target is OsTarget.ALPINE:
        target.sh("apk update", timeout=PACKAGE_TIMEOUT_SECONDS)
        target.sh(
            "sed -i '/^P:jq$/,/^$/ s/^V:.*/V:0.0.1-r0/' /lib/apk/db/installed"
            ' && awk \'BEGIN { RS = ""; ORS = "\\n\\n" }'
            ' $0 ~ /(^|\\n)P:jq\\n/ { sub(/C:[^\\n]*/, "C:' + FAKE_CHECKSUM + "\") } { print }'"
            " /lib/apk/db/installed > /tmp/db && cp /tmp/db /lib/apk/db/installed"
        )
    else:
        target.sh("apt-get update -qq", timeout=PACKAGE_TIMEOUT_SECONDS)
        target.sh(
            "sed -i '/^Package: jq$/,/^$/ s/^Version: .*/Version: 0.0.1/' /var/lib/dpkg/status"
        )


@pytest.mark.parametrize(("image", "os_target"), EVERY)
def test_latest_installs_a_missing_package_leaves_a_current_one_and_upgrades_one_that_is_behind(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    latest = script(os_target, state="latest")

    missing = target.run(latest, env=CHECK)
    first = target.run(latest)
    current = target.run(latest, env=CHECK)
    make_behind(target, os_target)
    behind = target.run(latest, env=CHECK)
    upgraded = target.run(latest)
    settled = target.run(latest, env=CHECK)

    assert (missing.returncode, first.returncode) == (3, 0), missing.stderr + first.stderr
    assert current.returncode == 0, current.stderr
    assert behind.returncode == 3, behind.stderr
    assert upgraded.returncode == 0, upgraded.stderr
    assert settled.returncode == 0, settled.stderr


def test_purged_removes_the_configuration_a_plain_removal_leaves_and_a_second_run_is_quiet(
    box: Callable[[str], Box],
) -> None:
    target = box(DEBIAN)
    target.install("logrotate")
    target.sh("DEBIAN_FRONTEND=noninteractive apt-get remove -y -qq logrotate")
    status = "dpkg-query -W -f='${db:Status-Status}' logrotate"
    purged = compile_steps(
        step(module="package", name="logrotate", state="purged"),
        targets=Targets.of([OsTarget.DEBIAN]),
    )

    leftover = target.sh(f"{status} || true")
    check = target.run(purged, env=CHECK)
    applied = target.run(purged)
    after = target.sh(f"{status} 2>/dev/null || echo gone")
    again = target.run(purged, env=CHECK)

    assert leftover == "config-files"
    assert check.returncode == 3, check.stderr
    assert applied.returncode == 0, applied.stderr
    assert after == "not-installed"
    assert again.returncode == 0, again.stderr


@pytest.mark.parametrize(("image", "os_target"), EVERY)
def test_a_pinned_version_installs_that_version_and_a_different_pin_would_change_it(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    if os_target is OsTarget.ALPINE:
        target.sh("apk update", timeout=PACKAGE_TIMEOUT_SECONDS)
        wanted = target.sh(
            f"apk search -e -v {PACKAGE} | awk '{{ print $1 }}' | sed 's/^{PACKAGE}-//'"
        )
    else:
        target.sh("apt-get update -qq", timeout=PACKAGE_TIMEOUT_SECONDS)
        wanted = target.sh(f"apt-cache policy {PACKAGE} | awk '/Candidate:/ {{ print $2 }}'")
    pinned = script(os_target, version=wanted)
    other = script(os_target, version="0.0.1")

    install = target.run(pinned)
    held = target.run(pinned, env=CHECK)
    elsewhere = target.run(other, env=CHECK)

    assert install.returncode == 0, install.stderr
    assert held.returncode == 0, held.stderr
    assert elsewhere.returncode == 3, elsewhere.stderr


@pytest.mark.parametrize(
    ("image", "os_target"), [(DEBIAN, OsTarget.DEBIAN), (ALPINE, OsTarget.ALPINE)]
)
@pytest.mark.parametrize("state", ["restarted", "reloaded"])
def test_a_restart_runs_every_time_and_a_check_never_runs_it(
    box: Callable[[str], Box], image: str, os_target: OsTarget, state: str
) -> None:
    target = box(image)
    verb = "restart" if state == "restarted" else "reload"
    if os_target is OsTarget.ALPINE:
        install_stub(
            target,
            "rc-service",
            _RC_SERVICE_STUB.replace(
                "stop)", f'{verb}) echo "{verb} $1" >> /var/lib/stub/log ;;\n  stop)'
            ),
        )
    else:
        install_stub(
            target,
            "systemctl",
            _SYSTEMCTL_STUB.replace(
                "stop)", f'{verb}) echo "{verb} $2" >> /var/lib/stub/log ;;\n  stop)'
            ),
        )
    restart = compile_steps(
        step(module="service", name="nginx", state=state), targets=Targets.of([os_target])
    )

    checked = target.run(restart, env=CHECK)
    untouched = target.sh("cat /var/lib/stub/log 2>/dev/null || true")
    target.run(restart)
    target.run(restart)

    assert checked.returncode == 0, checked.stderr
    assert "would change: none; not checked: 1" in checked.stderr
    assert untouched == ""
    assert target.sh("cat /var/lib/stub/log").splitlines() == [f"{verb} nginx"] * 2
