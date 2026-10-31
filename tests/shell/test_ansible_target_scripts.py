"""The Ansible play run by the real `ansible-playbook` against the container itself
(`ANSIBLE_TARGET_SPEC.md`)."""

from __future__ import annotations

import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest

from src.app.domain.compiler.ansible import compile_ansible
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import DirectoryPayload, RawShellPayload
from tests.shell.test_compiled_scripts import ALPINE, PACKAGE_TIMEOUT_SECONDS, Box

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.shell


@pytest.fixture(scope="module")
def controller() -> Iterator[Box]:
    """Alpine is both the controller and the host: Ansible connects to itself locally."""
    opened = Box(ALPINE)
    try:
        opened.sh("apk add --no-cache ansible-core", timeout=PACKAGE_TIMEOUT_SECONDS)
        yield opened
    finally:
        subprocess.run(["docker", "rm", "-f", opened.container], capture_output=True, check=False)


def run_play(box: Box, *extra: str) -> subprocess.CompletedProcess[str]:
    compiled = compile_ansible(
        version_id=VersionId(uuid.uuid4()),
        version_number=1,
        targets=Targets.of([OsTarget.ALPINE]),
        version_context=StepContext(),
        steps=[
            (StepContext(), DirectoryPayload(module="directory", path="/srv/app")),
            (
                StepContext(cwd="/srv/app"),
                RawShellPayload(module="raw_shell", script='echo "{{ 7 * 7 }} ${DB_URL}" > out'),
            ),
        ],
        required_variables=["DB_URL"],
    )
    assert compiled.content is not None
    subprocess.run(
        ["docker", "exec", "-i", box.container, "sh", "-c", "cat > /tmp/play.yml"],
        input=compiled.content,
        text=True,
        check=True,
    )
    return subprocess.run(
        [
            "docker", "exec", box.container,
            "ansible-playbook", "-i", "localhost,", "-c", "local", "/tmp/play.yml", *extra,
        ],
        capture_output=True,
        text=True,
        timeout=PACKAGE_TIMEOUT_SECONDS,
    )  # fmt: skip


def test_the_play_reaches_the_state_and_takes_author_text_literally(controller: Box) -> None:
    ran = run_play(controller, "-e", "DB_URL=postgres://db")

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert controller.sh("cat /srv/app/out") == "{{ 7 * 7 }} postgres://db"


def test_a_missing_variable_stops_the_play_before_any_step(controller: Box) -> None:
    controller.sh("rm -rf /srv/app")

    ran = run_play(controller)

    assert ran.returncode != 0
    assert "DB_URL" in ran.stdout
    assert controller.sh("test -d /srv/app && echo yes || echo no") == "no"
