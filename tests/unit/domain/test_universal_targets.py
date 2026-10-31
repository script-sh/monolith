"""Universal playbooks (`UNIVERSAL_SPEC.md`): the target set, the hash, the emitted script."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from src.app.domain.compiler import compile_version, step_fragment
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets, TargetsError
from src.app.domain.playbooks.value_objects.version_fingerprint import fingerprint_of
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import FilePayload, PackagePayload, StepPayload
from src.app.domain.steps.services.step_factory import canonical_step
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.domain.workspaces.policy import DenyRule, WorkspacePolicy

NGINX_HASH = "343178d7ca173250d9cb66ccd7661fbfe3661b147b7be20fe9972962c5c50ee8"
EVERY = Targets.every()
APT_ONLY = Targets.of([OsTarget.DEBIAN, OsTarget.UBUNTU])
BUILD_TOOLS = PackagePayload(module="package", name="build-essential", names={"apk": "build-base"})
HELLO = FilePayload(module="file", path="/etc/hello", content="hi\n")


def compile_for(targets: Targets, *payloads: StepPayload) -> str:
    return compile_version(
        version_id=VersionId(uuid.UUID(int=1)),
        version_number=1,
        targets=targets,
        version_context=StepContext(),
        steps=[
            (VersionStep(index=i, step_hash=StepHash(str(i) * 64), context=StepContext()), p)
            for i, p in enumerate(payloads)
        ],
    )


def test_a_package_without_names_keeps_the_hash_it_was_stored_under() -> None:
    """U4: the hash was taken before `names` existed; a materialised `names: null` would
    re-hash every package step ever stored."""
    assert (
        canonical_step(PackagePayload(module="package", name="nginx")).hash_id.value == NGINX_HASH
    )


def test_one_set_has_one_spelling_and_a_duplicate_is_refused() -> None:
    reordered = Targets.of([OsTarget.ALPINE, OsTarget.DEBIAN])
    ordered = Targets.of([OsTarget.DEBIAN, OsTarget.ALPINE])

    assert fingerprint_of(reordered, StepContext(), []) == fingerprint_of(
        ordered, StepContext(), []
    )
    with pytest.raises(TargetsError):
        Targets.of([OsTarget.UBUNTU, OsTarget.UBUNTU])
    with pytest.raises(TargetsError):
        Targets.of([])


def test_an_empty_names_is_refused_rather_than_stored() -> None:
    with pytest.raises(ValidationError):
        PackagePayload(module="package", name="nginx", names={})


def test_one_family_has_no_dispatch_and_two_dispatch_only_what_differs() -> None:
    one_family = compile_for(APT_ONLY, BUILD_TOOLS, HELLO)
    universal = compile_for(EVERY, BUILD_TOOLS, HELLO)

    assert "_scriptsh_family" not in one_family
    assert universal.count("_family=$(_scriptsh_family)") == 1
    assert "apk info -e -- build-base" in universal
    assert "build-essential" in universal


def test_a_dispatching_fragment_carries_its_own_probe() -> None:
    """U7: a Dockerfile `RUN` or an Ansible task has no script prologue to lean on."""
    fragment = step_fragment(BUILD_TOOLS, StepContext(), StepContext(), EVERY)

    assert fragment.index("_scriptsh_family() {") < fragment.index("_family=$(_scriptsh_family)")


def test_every_script_names_its_targets_before_the_first_step() -> None:
    script = compile_for(APT_ONLY, HELLO)

    assert script.index("the playbook runs on") < script.index("_step=1")
    assert '"ubuntu, debian"' in script


def test_a_denied_package_cannot_hide_behind_its_alpine_name() -> None:
    """U11."""
    policy = WorkspacePolicy.build([DenyRule.parse("package", "build-base")], "off")
    document = dict(canonical_step(BUILD_TOOLS).document)

    found = policy.violations([(3, document)])

    assert [(v.step_index, v.field) for v in found] == [(3, "steps.3.names.apk")]
