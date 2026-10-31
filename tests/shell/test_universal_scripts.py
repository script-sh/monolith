"""One universal version on every image it names, and on one it does not (`UNIVERSAL_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.modules import FilePayload, PackagePayload
from tests.shell.test_compiled_scripts import ALPINE, DEBIAN, UBUNTU, Box, box, compile_steps

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["box"]

pytestmark = pytest.mark.shell

STEPS = (
    PackagePayload(module="package", name="build-essential", names={"apk": "build-base"}),
    FilePayload(module="file", path="/etc/universal", content="one script\n"),
)


@pytest.mark.parametrize("image", [UBUNTU, DEBIAN, ALPINE])
def test_one_script_runs_everywhere_it_names_and_then_checks_clean(
    box: Callable[[str], Box], image: str
) -> None:
    script = compile_steps(*STEPS, targets=Targets.every())
    target = box(image)

    run = target.run(script)
    check = target.run(script, env={"SCRIPTSH_CHECK": "1"})

    assert run.returncode == 0, run.stderr
    assert check.returncode == 0, check.stderr
    assert "would change: none" in check.stderr


def test_a_machine_it_does_not_name_is_left_untouched(box: Callable[[str], Box]) -> None:
    script = compile_steps(*STEPS, targets=Targets.of([OsTarget.UBUNTU, OsTarget.ALPINE]))
    target = box(DEBIAN)

    run = target.run(script)

    assert run.returncode == 1
    assert "this machine is debian; the playbook runs on ubuntu, alpine" in run.stderr
    assert "stopped at step 0" in run.stderr
    assert target.sh("test -e /etc/universal && echo yes || echo no").strip() == "no"


def test_a_derivative_runs_as_what_it_is_like(box: Callable[[str], Box]) -> None:
    script = compile_steps(STEPS[1], targets=Targets.of([OsTarget.DEBIAN]))
    target = box(UBUNTU)
    target.sh("printf 'ID=linuxmint\\nID_LIKE=\"ubuntu debian\"\\n' > /etc/os-release")

    run = target.run(script)

    assert run.returncode == 0, run.stderr
