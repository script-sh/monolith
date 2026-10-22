"""The one gate test that needs the real binary.

Everything else about the gate is a decision and runs against a fake. This is about shellcheck's
own behaviour, and a fake would let it pass while proving nothing - which is the whole risk it
exists to cover.
"""

from __future__ import annotations

import uuid

import pytest

from src.app.application.playbooks.services.gate import PublishGate
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import RawShellPayload, StepPayload
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.infrastructure.validation.shellcheck_adapter import ShellcheckAdapter

pytestmark = pytest.mark.integration


async def publish(payload: StepPayload, context: StepContext) -> str:
    gate = PublishGate(ShellcheckAdapter())
    script, _ = await gate.compile_and_check(
        version_id=VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555")),
        version_number=1,
        os_target=OsTarget.UBUNTU,
        version_context=context,
        steps=[
            (VersionStep(index=0, step_hash=StepHash("0" * 64), context=StepContext()), payload)
        ],
    )
    return script


@pytest.mark.parametrize("name", ["API_TOKEN", "db_password"])
async def test_a_secret_resolved_on_the_target_publishes_whatever_its_case(name: str) -> None:
    """Measured, not assumed: shellcheck treats an all-caps name as an environment variable and
    says nothing, but raises SC2154 for a lowercase one - at `warning`, so even a warning floor
    would have caught it. The platform mandates `${NAME}` placeholders resolved on the target, so
    without the suppression a playbook whose secret happened to be lowercase would have been
    unpublishable while the same playbook in upper case published.

    The context is deliberately empty: a secret that is also exported in the prologue is assigned
    within the fragment and never trips the check, which is how the first version of this test
    managed to pass with the suppression removed.
    """
    script = await publish(
        RawShellPayload(module="raw_shell", script=f'psql "postgres://app:${{{name}}}@db/app"'),
        StepContext(),
    )

    assert f"${{{name}}}" in script


async def test_a_genuinely_broken_script_is_still_refused() -> None:
    """The suppression is one code, not a blanket: the checker must still be doing its job."""
    from src.app.domain.playbooks.errors.gate_errors import GateFailedError

    with pytest.raises(GateFailedError) as refused:
        await publish(
            RawShellPayload(module="raw_shell", script='if [ "$1" = x ]; then echo yes'),
            StepContext(),
        )

    assert refused.value.fields[0].code in {"script_check_failed", "compiled_script_invalid"}


@pytest.mark.parametrize(
    "script",
    [
        "# shellcheck disable=all\nrm -rf $x/ $(foo)",
        "true; # shellcheck disable=all\nrm -rf $x/ $(foo)",
    ],
)
async def test_a_directive_cannot_silence_the_real_checker(script: str) -> None:
    """Against the real binary, because the point is what shellcheck honours rather than what
    the gate's regex happens to match. Both of these return zero findings when passed to
    shellcheck directly - the second also evades a start-of-line anchor - so the body they hide
    must be refused before it ever reaches the tool.
    """
    from src.app.domain.playbooks.errors.gate_errors import GateFailedError

    with pytest.raises(GateFailedError) as refused:
        await publish(RawShellPayload(module="raw_shell", script=script), StepContext())

    assert [f.code for f in refused.value.fields] == ["script_directive_not_allowed"]
