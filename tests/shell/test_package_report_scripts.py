"""A report carries the source packages a machine installed (`VULNERABILITIES_SPEC.md` V1)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.modules import PackagePayload
from tests.shell.test_compiled_scripts import (
    ALPINE,
    DEBIAN,
    PACKAGE_TIMEOUT_SECONDS,
    Box,
    box,
    compile_steps,
)
from tests.shell.test_run_history_scripts import Received, listener

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.shell

__all__ = ["box", "listener"]


def reported(received: Received) -> dict[str, str]:
    [(_, _, query, _)] = received.requests
    return dict(pair.split("=", 1) for pair in query["packages"][0].split(","))


def test_debian_reports_the_source_package_with_its_plus_intact(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    origin, received = listener
    target = box(DEBIAN)
    target.install("curl")

    done = target.run(
        compile_steps(
            PackagePayload(module="package", name="libc6"),
            PackagePayload(module="package", name="curl"),
        ),
        timeout=PACKAGE_TIMEOUT_SECONDS,
        env={"SCRIPTSH_REPORT": origin},
    )

    assert done.returncode == 0, done.stderr
    packages = reported(received)
    assert set(packages) == {"glibc", "curl"}
    assert packages["glibc"] == target.sh("dpkg-query -W -f='${source:Version}' libc6")
    assert "+" in packages["glibc"]


def test_alpine_reports_the_origin_and_version(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    origin, received = listener
    target = box(ALPINE)

    done = target.run(
        compile_steps(
            PackagePayload(module="package", name="libcrypto3"),
            targets=Targets.of([OsTarget.ALPINE]),
        ),
        timeout=PACKAGE_TIMEOUT_SECONDS,
        env={"SCRIPTSH_REPORT": origin},
    )

    assert done.returncode == 0, done.stderr
    packages = reported(received)
    assert list(packages) == ["openssl"]
    assert packages["openssl"] in target.sh("apk list -I libcrypto3")
