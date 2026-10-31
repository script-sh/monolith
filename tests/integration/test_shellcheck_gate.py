"""The one gate test that needs the real binary.

Everything else about the gate is a decision and runs against a fake. This is about shellcheck's
own behaviour, and a fake would let it pass while proving nothing - which is the whole risk it
exists to cover.
"""

from __future__ import annotations

import uuid

import pytest

from src.app.application.playbooks.services.gate import PublishGate
from src.app.domain.playbooks.errors.gate_errors import GateFailedError
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    PackagePayload,
    RawShellPayload,
    StepPayload,
)
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.infrastructure.validation.shellcheck_adapter import ShellcheckAdapter

pytestmark = pytest.mark.integration


async def publish_many(payloads: list[StepPayload], version_context: StepContext) -> str:
    """Takes a list because a one-step helper cannot see anything that only happens *between*
    subshells, and that blind spot is what let SC2030/SC2031 reach a release.
    """
    gate = PublishGate(ShellcheckAdapter())
    script, _ = await gate.compile_and_check(
        version_id=VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555")),
        version_number=1,
        targets=Targets.of([OsTarget.UBUNTU]),
        version_context=version_context,
        steps=[
            (
                VersionStep(index=i, step_hash=StepHash(str(i) * 64), context=StepContext()),
                payload,
            )
            for i, payload in enumerate(payloads)
        ],
    )
    return script


async def publish(payload: StepPayload, context: StepContext) -> str:
    return await publish_many([payload], context)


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
    with pytest.raises(GateFailedError) as refused:
        await publish(RawShellPayload(module="raw_shell", script=script), StepContext())

    assert [f.code for f in refused.value.fields] == ["script_directive_not_allowed"]


async def test_two_steps_sharing_one_env_key_publish() -> None:
    """The defect a single-step helper hid through five spec rounds and three code reviews.

    Each step is emitted inside its own `( … )` so nothing leaks between them, which means the
    version's context is re-applied in every one of those subshells. From the second step on,
    shellcheck reads the assembled script, sees `NODE_ENV` assigned in one subshell and assigned
    again in the next, and reports SC2030/SC2031 - the isolation working as designed, described
    as a bug. Until these were scoped out of the assembly check, **every** playbook with two
    steps and one environment variable was unpublishable, the documented example in
    `FRONTEND_INTEGRATION.md` §3 among them.
    """
    script = await publish_many(
        [
            PackagePayload(module="package", name="nginx"),
            PackagePayload(module="package", name="curl"),
        ],
        StepContext(env={"NODE_ENV": "production"}),
    )

    assert script.count('export NODE_ENV="production"') == 2


async def test_a_subshell_that_loses_an_assignment_inside_one_step_is_still_refused() -> None:
    """The scoping is what keeps the previous test from being a hole.

    Excluding these two codes at the shellcheck invocation, the way `SUPPRESSED_CHECKS` does,
    would also blind the per-step check - where a subshell in somebody's own script really can
    swallow an assignment they meant to keep. They are dropped from the assembly only.
    """
    with pytest.raises(GateFailedError) as refused:
        await publish(
            RawShellPayload(module="raw_shell", script='total=0\n( total=5 )\necho "$total"'),
            StepContext(),
        )

    assert {f.message.split(":")[0] for f in refused.value.fields} == {"SC2030", "SC2031"}


async def test_a_quoted_heredoc_publishes_through_the_real_gate() -> None:
    """The idiomatic way to write a config file from a script. bashlex alone refuses it; the gate
    shows bashlex a heredoc-free copy and shellcheck the real text (`GROUNDWORK_SPEC.md` H)."""
    script = await publish(
        RawShellPayload(
            module="raw_shell",
            script="cat > /etc/app.conf <<'EOF'\nhome=$HOME\nquote=\"'\"\nEOF\n",
        ),
        StepContext(),
    )

    assert "home=$HOME" in script


async def test_a_script_broken_after_its_heredoc_is_still_refused() -> None:
    with pytest.raises(GateFailedError):
        await publish(
            RawShellPayload(
                module="raw_shell", script="cat > /a <<'EOF'\nok\nEOF\nif true; then\n  echo x\n"
            ),
            StepContext(),
        )
