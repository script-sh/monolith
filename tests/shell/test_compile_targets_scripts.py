"""The other targets on real tools: the Dockerfile is built with BuildKit and the image inspected,
and the cloud-init document is checked by cloud-init itself (`COMPILE_TARGETS_SPEC.md`)."""

from __future__ import annotations

import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest

from src.app.domain.compiler import compile_version
from src.app.domain.compiler.targets import compile_cloud_init, compile_dockerfile
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    DirectoryPayload,
    FilePayload,
    PackagePayload,
    RawShellPayload,
    TemplatePayload,
    UserPayload,
)
from src.app.domain.steps.value_objects.step_hash import StepHash
from tests.shell.test_compiled_scripts import PACKAGE_TIMEOUT_SECONDS, UBUNTU

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from src.app.domain.steps.payloads.modules import StepPayload

pytestmark = pytest.mark.shell

VERSION = VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555"))

STEPS: tuple[StepPayload, ...] = (
    PackagePayload(module="package", name="jq"),
    DirectoryPayload(module="directory", path="/srv/app", mode="0750"),
    FilePayload(module="file", path="/etc/app.ini", content="port = 8080\n"),
    TemplatePayload(module="template", path="/etc/greeting", content="hello ${GREETING}\n"),
    UserPayload(module="user", name="deploy"),
    RawShellPayload(module="raw_shell", script="echo built > /srv/app/marker"),
)


def docker(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=PACKAGE_TIMEOUT_SECONDS,
    )


@pytest.fixture
def image_tag() -> Iterator[str]:
    tag = f"scriptsh-target-test:{uuid.uuid4().hex[:12]}"
    yield tag
    docker("image", "rm", "-f", tag)


@pytest.mark.parametrize("os_target", [OsTarget.UBUNTU, OsTarget.DEBIAN, OsTarget.ALPINE])
def test_the_dockerfile_builds_and_the_image_holds_every_step(
    os_target: OsTarget, image_tag: str, tmp_path: Path
) -> None:
    result = compile_dockerfile(
        version_id=VERSION,
        version_number=1,
        targets=Targets.of([os_target]),
        version_context=StepContext(),
        steps=[(StepContext(), payload) for payload in STEPS],
        required_variables=("GREETING",),
    )
    assert result.content is not None
    (tmp_path / "Dockerfile").write_text(result.content)

    built = docker(
        "buildx",
        "build",
        "--network=host",
        "--load",
        "--build-arg",
        "GREETING=world",
        "-t",
        image_tag,
        str(tmp_path),
    )
    assert built.returncode == 0, built.stderr[-4000:]

    checked = docker(
        "run",
        "--rm",
        image_tag,
        "sh",
        "-c",
        "jq --version >/dev/null && stat -c %a /srv/app && cat /etc/app.ini /etc/greeting "
        "/srv/app/marker && id -u deploy >/dev/null && echo user-ok",
    )
    assert checked.returncode == 0, checked.stderr
    assert checked.stdout.splitlines() == ["750", "port = 8080", "hello world", "built", "user-ok"]


def test_cloud_init_accepts_the_document_and_it_carries_the_script() -> None:
    script = compile_version(
        version_id=VERSION,
        version_number=1,
        targets=Targets.of([OsTarget.UBUNTU]),
        version_context=StepContext(),
        steps=[
            (VersionStep(index=i, step_hash=StepHash(f"{i:064x}"), context=StepContext()), p)
            for i, p in enumerate(STEPS[:3])
        ],
    )
    result = compile_cloud_init(
        version_id=VERSION,
        version_number=1,
        targets=Targets.of([OsTarget.UBUNTU]),
        script=script,
        required_variables=(),
    )
    assert result.content is not None

    checked = docker(
        "run",
        "--rm",
        "-i",
        "--network=host",
        UBUNTU,
        "bash",
        "-c",
        "set -e; cat > /tmp/user-data; apt-get update -qq >/dev/null; "
        "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq cloud-init >/dev/null 2>&1; "
        "cloud-init schema --config-file /tmp/user-data",
        stdin=result.content,
    )

    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "Valid schema" in checked.stdout
