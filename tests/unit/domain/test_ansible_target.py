"""`ANSIBLE_TARGET_SPEC.md` A2-A5, A7."""

from __future__ import annotations

import uuid

import yaml

from src.app.domain.compiler.ansible import ALPINE_BASH, UNSAFE_TAG, compile_ansible
from src.app.domain.compiler.script import step_fragment
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import PackagePayload, RawShellPayload, StepPayload

VERSION = VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555"))
STEPS: list[tuple[StepContext, StepPayload]] = [
    (StepContext(), PackagePayload(module="package", name="curl")),
    (StepContext(cwd="/srv"), RawShellPayload(module="raw_shell", script="echo '{{ x }}'")),
]


class _AnsibleLoader(yaml.SafeLoader):
    pass


_AnsibleLoader.add_constructor(
    UNSAFE_TAG,
    lambda loader, node: {"unsafe": loader.construct_scalar(node)},  # type: ignore[arg-type]
)


def play(os_target: OsTarget, variables: list[str] | None = None) -> tuple[str, dict[str, object]]:
    compiled = compile_ansible(
        version_id=VERSION,
        version_number=4,
        targets=Targets.of([os_target]),
        version_context=StepContext(),
        steps=STEPS,
        required_variables=variables or [],
    )
    assert compiled.content is not None
    return compiled.content, yaml.load(compiled.content, Loader=_AnsibleLoader)[0]


def test_one_task_per_step_each_running_its_own_fragment_as_unsafe_text() -> None:
    _, loaded = play(OsTarget.UBUNTU)
    tasks = loaded["tasks"]
    assert isinstance(tasks, list)

    commands = [task["ansible.builtin.shell"]["cmd"] for task in tasks]

    assert len(tasks) == 3
    assert tasks[0]["name"] == {"unsafe": "the package index is fresh"}
    assert commands[1:] == [
        {"unsafe": step_fragment(payload, StepContext(), context, Targets.of([OsTarget.UBUNTU]))}
        for context, payload in STEPS
    ]
    assert [task["name"]["unsafe"][:5] for task in tasks[1:]] == ["[1/2]", "[2/2]"]


def test_alpine_installs_bash_without_python_and_needs_no_index_refresh() -> None:
    _, loaded = play(OsTarget.ALPINE)
    tasks = loaded["tasks"]
    assert isinstance(tasks, list)

    assert tasks[0] == {"name": "bash is installed", "ansible.builtin.raw": ALPINE_BASH}
    assert len(tasks) == 3


def test_each_variable_is_mandatory_and_the_bytes_never_change() -> None:
    first, loaded = play(OsTarget.DEBIAN, ["DB_URL", "API_KEY"])
    second, _ = play(OsTarget.DEBIAN, ["DB_URL", "API_KEY"])

    assert loaded["environment"] == {
        "DB_URL": "{{ DB_URL | mandatory }}",
        "API_KEY": "{{ API_KEY | mandatory }}",
    }
    assert first == second
