"""The Dockerfile and cloud-init compilers (`COMPILE_TARGETS_SPEC.md`)."""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING

import pytest
import yaml

from src.app.domain.compiler.targets import compile_cloud_init, compile_dockerfile, script_path
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    CommandPayload,
    DirectoryPayload,
    PackagePayload,
    RawShellPayload,
    ServicePayload,
    SysctlPayload,
)

if TYPE_CHECKING:
    from src.app.domain.steps.payloads.modules import StepPayload

VERSION = VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555"))


def dockerfile(
    *payloads: StepPayload,
    targets: Targets = Targets.of([OsTarget.DEBIAN]),
    variables: tuple[str, ...] = (),
) -> tuple[str | None, list[tuple[int | None, str]]]:
    result = compile_dockerfile(
        version_id=VERSION,
        version_number=3,
        targets=targets,
        version_context=StepContext(),
        steps=[(StepContext(), payload) for payload in payloads],
        required_variables=variables,
    )
    return result.content, [(f.step_index, f.code) for f in result.findings]


def package(name: str) -> PackagePayload:
    return PackagePayload(module="package", name=name)


def shell(script: str) -> RawShellPayload:
    return RawShellPayload(module="raw_shell", script=script)


def test_each_step_an_image_cannot_hold_is_named_and_nothing_is_offered() -> None:
    content, findings = dockerfile(
        package("nginx"),
        ServicePayload(module="service", name="nginx", state="started"),
        CommandPayload(module="command", argv=["ldconfig"]),
        SysctlPayload(module="sysctl", key="vm.swappiness", value="10"),
        CommandPayload(module="command", argv=["systemctl", "reload", "nginx"]),
    )

    assert content is None
    assert findings == [(1, "not_in_an_image"), (3, "not_in_an_image"), (4, "not_in_an_image")]


def test_one_run_per_step_in_order_with_one_index_refresh_before_the_first() -> None:
    content, _ = dockerfile(package("jq"), DirectoryPayload(module="directory", path="/srv/app"))

    assert content is not None
    runs = [line for line in content.splitlines() if line.startswith("RUN ")]
    assert runs[0].startswith("RUN DEBIAN_FRONTEND=noninteractive apt-get update")
    assert runs[1:] == ["RUN <<'SCRIPTSH_STEP_1'", "RUN <<'SCRIPTSH_STEP_2'"]
    assert content.count("apt-get update") == 1
    assert "FROM debian:12\n" in content


def test_alpine_installs_bash_first_and_needs_no_index_refresh() -> None:
    content, _ = dockerfile(package("jq"), targets=Targets.of([OsTarget.ALPINE]))

    assert content is not None
    runs = [line for line in content.splitlines() if line.startswith("RUN ")]
    assert runs[0] == "RUN apk add --no-cache bash"
    assert "apt-get" not in content


def test_no_package_step_means_no_index_refresh() -> None:
    content, _ = dockerfile(shell("echo hi"))

    assert content is not None
    assert "apt-get update" not in content


def test_each_variable_becomes_a_build_argument() -> None:
    content, _ = dockerfile(shell("echo hi"), variables=("API_TOKEN", "DB_PASSWORD"))

    assert content is not None
    assert "ARG API_TOKEN\nARG DB_PASSWORD\n" in content


def test_a_step_line_that_would_end_its_heredoc_refuses_the_target() -> None:
    content, findings = dockerfile(shell("echo before\nSCRIPTSH_STEP_1\necho after"))

    assert content is None
    assert findings == [(0, "heredoc_collision")]


def test_the_same_version_compiles_to_the_same_bytes() -> None:
    steps = (package("jq"), shell("echo hi"))

    assert dockerfile(*steps)[0] == dockerfile(*steps)[0]


AWKWARD_SCRIPT = (
    "#!/usr/bin/env bash\n"
    "set -euo pipefail\n"
    "  # leading spaces: and a colon\n"
    "echo 'trailing space' \n"
    "\tprintf '%s\\n' \"tab first\"\n"
    'echo "unicode — ✓"\n'
    "key: value\n"
    "- not a list\n"
    "\n"
)


@pytest.mark.parametrize("script", [AWKWARD_SCRIPT, "#!/usr/bin/env bash\necho plain\n"])
def test_cloud_init_carries_the_script_byte_for_byte_and_names_its_hash(script: str) -> None:
    result = compile_cloud_init(
        version_id=VERSION,
        version_number=3,
        targets=Targets.of([OsTarget.UBUNTU]),
        script=script,
        required_variables=(),
    )

    assert result.content is not None
    assert result.content.startswith("#cloud-config\n")
    parsed = yaml.safe_load(result.content)
    [written] = parsed["write_files"]
    assert written["content"] == script
    assert written["path"] == script_path(VERSION)
    assert parsed["runcmd"] == [["bash", script_path(VERSION)]]
    assert hashlib.sha256(script.encode()).hexdigest() in result.content
    assert "packages" not in parsed


def test_cloud_init_on_alpine_installs_bash() -> None:
    result = compile_cloud_init(
        version_id=VERSION,
        version_number=3,
        targets=Targets.of([OsTarget.ALPINE]),
        script="#!/usr/bin/env bash\n",
        required_variables=(),
    )

    assert result.content is not None
    assert yaml.safe_load(result.content)["packages"] == ["bash"]


def test_cloud_init_refuses_a_version_that_needs_variables() -> None:
    result = compile_cloud_init(
        version_id=VERSION,
        version_number=3,
        targets=Targets.of([OsTarget.UBUNTU]),
        script="#!/usr/bin/env bash\n",
        required_variables=("DB_PASSWORD",),
    )

    assert result.content is None
    assert [(f.step_index, f.code) for f in result.findings] == [(None, "needs_variables")]
    assert "DB_PASSWORD" in result.findings[0].message
