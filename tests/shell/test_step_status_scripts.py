"""Per-step status on real images (`COMMAND_CHANNEL_SPEC.md` C25-C28)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.modules import (
    CommandPayload,
    FilePayload,
    PackagePayload,
    RawShellPayload,
)
from tests.shell.test_compiled_scripts import ALPINE, DEBIAN, Box, box, compile_steps

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.shell

__all__ = ["box"]

STATUS_FILE = "/tmp/scriptsh-status"
WITH_STATUS = {"SCRIPTSH_STATUS_FILE": STATUS_FILE}
CHECK_WITH_STATUS = {**WITH_STATUS, "SCRIPTSH_CHECK": "1"}


def statuses(machine: Box) -> list[str]:
    lines = machine.sh(f"cat {STATUS_FILE}").splitlines()
    return [" ".join(line.split()[1:3]) for line in lines if line.startswith("step ")]


def playbook(os_target: OsTarget) -> str:
    return compile_steps(
        PackagePayload(module="package", name="jq"),
        FilePayload(module="file", path="/srv/motd", content="hello\n", mode="0644"),
        CommandPayload(module="command", argv=["true"]),
        targets=Targets.of([os_target]),
    )


@pytest.mark.parametrize(
    ("image", "os_target"), [(DEBIAN, OsTarget.DEBIAN), (ALPINE, OsTarget.ALPINE)]
)
def test_each_step_says_whether_it_changed_ran_or_drifted(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    machine = box(image)
    script = playbook(os_target)

    first = machine.run(script, env=WITH_STATUS)
    after_first = statuses(machine)
    second = machine.run(script, env=WITH_STATUS)
    after_second = statuses(machine)
    machine.sh("chmod 0600 /srv/motd")
    check = machine.run(script, env=CHECK_WITH_STATUS)
    after_check = statuses(machine)

    assert first.returncode == 0, first.stderr
    assert after_first == ["1 changed", "2 changed", "3 ran"]
    assert second.returncode == 0, second.stderr
    assert after_second == ["1 ok", "2 ok", "3 ran"]
    assert check.returncode == 3, check.stderr
    assert after_check == ["1 ok", "2 drift", "3 unchecked"]


def test_a_failing_step_is_the_last_line(box: Callable[[str], Box]) -> None:
    machine = box(DEBIAN)
    script = compile_steps(
        RawShellPayload(module="raw_shell", script="true"),
        RawShellPayload(module="raw_shell", script="exit 7"),
        RawShellPayload(module="raw_shell", script="touch /srv/never"),
        targets=Targets.of([OsTarget.DEBIAN]),
    )

    run = machine.run(script, env=WITH_STATUS)

    assert run.returncode == 7
    assert statuses(machine) == ["1 ran", "2 failed"]


def test_without_the_variable_the_run_prints_what_it_always_did(box: Callable[[str], Box]) -> None:
    machine = box(DEBIAN)
    script = compile_steps(
        FilePayload(module="file", path="/srv/motd", content="hello\n", mode="0644"),
        RawShellPayload(module="raw_shell", script="echo out; echo err >&2"),
        targets=Targets.of([OsTarget.DEBIAN]),
    )

    run = machine.run(script)

    assert run.returncode == 0, run.stderr
    assert run.stdout == "out\n"
    assert run.stderr == (
        "script.sh: [1/2] file /srv/motd\n"
        "script.sh: [2/2] raw_shell echo out; echo err >&2\n"
        "err\n"
        "script.sh: done, 2 steps\n"
    )
    assert machine.sh("ls /tmp") == ""
