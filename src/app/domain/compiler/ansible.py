"""The same version as an Ansible play (`ANSIBLE_TARGET_SPEC.md`).

Pure and deterministic, like the other targets: one task per step running that step's own fragment,
so the play describes the state the script does by construction. Every string that came from a
playbook is tagged `!unsafe`, because Ansible would otherwise evaluate any `{{ }}` in it as Jinja on
the controller.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import yaml

from src.app.domain.compiler._backends import APT_UPDATE, label_of, needs_index_refresh
from src.app.domain.compiler.script import COMPILER_VERSION, step_fragment
from src.app.domain.compiler.targets import TARGET_COMPILER_VERSION, CompiledTarget
from src.app.domain.playbooks.value_objects.os_target import Family, Targets

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.steps.payloads.modules import StepPayload

UNSAFE_TAG: Final = "!unsafe"
ALPINE_BASH: Final = "command -v bash >/dev/null 2>&1 || apk add --no-cache bash"


class Unsafe(str):
    """A string Ansible must take literally (A3)."""

    __slots__ = ()


class _Dumper(yaml.SafeDumper):
    pass


def _represent_unsafe(dumper: yaml.SafeDumper, value: Unsafe) -> Any:
    style = "|" if "\n" in value else '"'
    return dumper.represent_scalar(UNSAFE_TAG, str(value), style=style)


def _represent_text(dumper: yaml.SafeDumper, value: str) -> Any:
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_Dumper.add_representer(Unsafe, _represent_unsafe)
_Dumper.add_representer(str, _represent_text)


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor(
    UNSAFE_TAG,
    lambda loader, node: Unsafe(loader.construct_scalar(node)),  # type: ignore[arg-type]
)


def _shell(name: str, command: str) -> dict[str, Any]:
    return {
        "name": Unsafe(name),
        "ansible.builtin.shell": {"cmd": Unsafe(command), "executable": "/bin/bash"},
    }


def compile_ansible(
    *,
    version_id: VersionId,
    version_number: int,
    targets: Targets,
    version_context: StepContext,
    steps: Sequence[tuple[StepContext, StepPayload]],
    required_variables: Sequence[str],
) -> CompiledTarget:
    payloads = [payload for _, payload in steps]
    tasks: list[dict[str, Any]] = []
    if Family.APK in targets.families:
        tasks.append({"name": "bash is installed", "ansible.builtin.raw": ALPINE_BASH})
    if needs_index_refresh(Family.APT, payloads) and Family.APT in targets.families:
        refresh = (
            APT_UPDATE
            if len(targets.families) == 1
            else f"if command -v apt-get >/dev/null 2>&1; then {APT_UPDATE}; fi"
        )
        tasks.append(_shell("the package index is fresh", refresh))
    total = len(steps)
    fragments = [
        step_fragment(payload, version_context, step_context, targets)
        for step_context, payload in steps
    ]
    for position, (fragment, payload) in enumerate(zip(fragments, payloads, strict=True), 1):
        label = " ".join(label_of(payload).split())
        tasks.append(_shell(f"[{position}/{total}] {label}", fragment))

    play: dict[str, Any] = {
        "name": f"script.sh playbook version {version_number}",
        "hosts": "all",
        "become": True,
        "gather_facts": False,
    }
    if required_variables:
        # A4: from -e or a vault on the controller, and a missing one stops the play first.
        play["environment"] = {name: f"{{{{ {name} | mandatory }}}}" for name in required_variables}
    play["tasks"] = tasks

    header = [
        "---",
        f"# script.sh - playbook version {version_number} as an Ansible play",
        f"# version id: {version_id.value}",
        f"# targets:    {targets}",
        f"# compiler:   ansible v{TARGET_COMPILER_VERSION}, steps by v{COMPILER_VERSION}",
        "# Every step reports changed: the steps are idempotent but do not say what they did.",
    ]
    body = yaml.dump([play], Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10_000)
    content = "\n".join(header) + "\n" + body
    parsed = yaml.load(content, Loader=_Loader)
    commands = (
        [task["ansible.builtin.shell"]["cmd"] for task in parsed[0]["tasks"][-total:]]
        if total
        else []
    )
    if commands != fragments or not all(isinstance(command, Unsafe) for command in commands):
        raise ValueError("the Ansible round trip changed a step")
    return CompiledTarget(content=content, findings=())
