"""The same version as a Dockerfile or a cloud-init document (`COMPILE_TARGETS_SPEC.md`).

Pure, like the Bash compiler: the same version and target compiler always give the same bytes. The
Dockerfile is assembled from the very step fragments the Bash script is, and cloud-init carries the
stored script unchanged - which is what makes "the same desired state" a property of the
construction rather than a promise.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

import yaml

from src.app.domain.compiler._backends import APT_UPDATE, label_of, needs_index_refresh
from src.app.domain.compiler.script import COMPILER_VERSION, step_fragment
from src.app.domain.playbooks.value_objects.os_target import Family, OsTarget, Targets
from src.app.domain.steps.payloads.modules import CommandPayload, ServicePayload, SysctlPayload

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.steps.payloads.modules import StepPayload

TARGET_COMPILER_VERSION: Final = 1

BASE_IMAGES: Final[dict[OsTarget, str]] = {
    OsTarget.UBUNTU: "ubuntu:24.04",
    OsTarget.DEBIAN: "debian:12",
    OsTarget.ALPINE: "alpine:3.22",
}
_BUILD_TIME_PROGRAMS: Final = frozenset({"systemctl", "service", "sysctl", "hostname"})


class Target(StrEnum):
    BASH = "bash"
    DOCKERFILE = "dockerfile"
    CLOUD_INIT = "cloud-init"
    ANSIBLE = "ansible"


@dataclass(frozen=True, slots=True)
class TargetFinding:
    step_index: int | None
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class CompiledTarget:
    content: str | None
    findings: tuple[TargetFinding, ...]

    @property
    def ok(self) -> bool:
        return self.content is not None


def _refused(findings: list[TargetFinding]) -> CompiledTarget:
    return CompiledTarget(content=None, findings=tuple(findings))


def _one_line(text: str) -> str:
    return " ".join(text.split())


def dockerfile_refusals(payloads: Sequence[StepPayload]) -> list[TargetFinding]:
    """T6: what an image build cannot do. Named per step, so the owner sees which step to move
    out rather than a single "not supported"."""
    findings: list[TargetFinding] = []
    for index, payload in enumerate(payloads):
        match payload:
            case ServicePayload():
                findings.append(
                    TargetFinding(
                        index,
                        "not_in_an_image",
                        "A service cannot be started or enabled while an image is built; "
                        "nothing runs during a build.",
                    )
                )
            case SysctlPayload():
                findings.append(
                    TargetFinding(
                        index,
                        "not_in_an_image",
                        "A kernel setting belongs to the host, not to an image.",
                    )
                )
            case CommandPayload() if payload.argv[0] in _BUILD_TIME_PROGRAMS:
                findings.append(
                    TargetFinding(
                        index,
                        "not_in_an_image",
                        f"{payload.argv[0]} acts on a running system, which an image build is not.",
                    )
                )
    return findings


def compile_dockerfile(
    *,
    version_id: VersionId,
    version_number: int,
    targets: Targets,
    version_context: StepContext,
    steps: Sequence[tuple[StepContext, StepPayload]],
    required_variables: Sequence[str],
) -> CompiledTarget:
    """T5: one `RUN` per step, each a BuildKit heredoc running that step's own fragment under
    bash, so the image's layers line up with the playbook's steps."""
    payloads = [payload for _, payload in steps]
    refusals = dockerfile_refusals(payloads)
    if refusals:
        return _refused(refusals)

    total = len(steps)
    base = targets.values[0]
    lines = [
        "# syntax=docker/dockerfile:1",
        f"# script.sh - playbook version {version_number} as a Dockerfile",
        f"# version id: {version_id.value}",
        f"# targets:    {targets} (the image is the first)",
        f"# compiler:   dockerfile v{TARGET_COMPILER_VERSION}, steps by v{COMPILER_VERSION}",
        "",
        f"FROM {BASE_IMAGES[base]}",
    ]
    if required_variables:
        lines += [
            "",
            "# Resolved at build time from --build-arg. Build arguments are visible in the",
            "# image history: do not pass a secret this way.",
            *(f"ARG {name}" for name in required_variables),
        ]
    if base is OsTarget.ALPINE:
        lines += ["", "RUN apk add --no-cache bash"]
    if needs_index_refresh(base.family, payloads):
        lines += ["", f"RUN {APT_UPDATE}"]

    collisions: list[TargetFinding] = []
    for position, (step_context, payload) in enumerate(steps, start=1):
        delimiter = f"SCRIPTSH_STEP_{position}"
        fragment = step_fragment(payload, version_context, step_context, targets)
        if delimiter in fragment.splitlines():
            collisions.append(
                TargetFinding(
                    position - 1,
                    "heredoc_collision",
                    f"A line of this step reads {delimiter}, which would end the heredoc.",
                )
            )
            continue
        lines += [
            "",
            f"# step {position}/{total}: {_one_line(label_of(payload))}",
            f"RUN <<'{delimiter}'",
            "#!/usr/bin/env bash",
            fragment.rstrip("\n"),
            delimiter,
        ]
    if collisions:
        return _refused(collisions)
    return CompiledTarget(content="\n".join(lines) + "\n", findings=())


class _LiteralDumper(yaml.SafeDumper):
    pass


def _represent_text(dumper: yaml.SafeDumper, value: str) -> Any:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_LiteralDumper.add_representer(str, _represent_text)


def script_path(version_id: VersionId) -> str:
    return f"/var/lib/script.sh/{version_id.value}.sh"


def compile_cloud_init(
    *,
    version_id: VersionId,
    version_number: int,
    targets: Targets,
    script: str,
    required_variables: Sequence[str],
) -> CompiledTarget:
    """T3-T4: the stored script, byte for byte, written and run at first boot. Parsed back before
    it is returned, so a YAML quirk can never hand out a document that runs something else."""
    if required_variables:
        return _refused(
            [
                TargetFinding(
                    None,
                    "needs_variables",
                    "This version needs "
                    + ", ".join(required_variables)
                    + " at run time, and cloud-init has no channel for them that is not the "
                    "user-data itself - where every reader of the instance metadata sees them.",
                )
            ]
        )

    path = script_path(version_id)
    document: dict[str, Any] = {}
    if Family.APK in targets.families:
        document["packages"] = ["bash"]
    document["write_files"] = [
        {"path": path, "permissions": "0700", "owner": "root:root", "content": script}
    ]
    document["runcmd"] = [["bash", path]]

    digest = hashlib.sha256(script.encode()).hexdigest()
    header = [
        "#cloud-config",
        f"# script.sh - playbook version {version_number} as cloud-init",
        f"# version id: {version_id.value}",
        f"# targets:    {targets}",
        f"# compiler:   cloud-init v{TARGET_COMPILER_VERSION}",
        f"# script sha256: {digest} - the bytes the pull link serves",
    ]
    body = yaml.dump(
        document, Dumper=_LiteralDumper, sort_keys=False, allow_unicode=True, width=10_000
    )
    content = "\n".join(header) + "\n" + body
    if yaml.safe_load(content)["write_files"][0]["content"] != script:
        raise ValueError("cloud-init round trip changed the script")
    return CompiledTarget(content=content, findings=())
