"""What the gate refuses, and what it must not refuse.

Most of these run against a fake checker: the gate's job is to decide, and only one assertion in
this file is about shellcheck's own behaviour. That one lives in the integration suite, against
the real binary, because a fake would let it pass while proving nothing.
"""

from __future__ import annotations

import uuid

import pytest

from src.app.application.common.ports.script_checker import (
    ScriptChecker,
    ScriptCheckerUnavailableError,
    ScriptFinding,
)
from src.app.application.playbooks.services.gate import PublishGate, gate_version
from src.app.domain.playbooks.errors.gate_errors import GateFailedError, GateUnavailableError
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    AssertPayload,
    CommandPayload,
    DirectoryPayload,
    PackagePayload,
    RawShellPayload,
    StepPayload,
    TemplatePayload,
)
from src.app.domain.steps.value_objects.step_hash import StepHash

VERSION_ID = VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555"))


class FakeChecker(ScriptChecker):
    def __init__(self, findings: list[ScriptFinding] | None = None) -> None:
        self.findings = findings or []
        self.calls = 0

    async def check(self, fragments: object) -> list[ScriptFinding]:
        self.calls += 1
        return self.findings

    async def version(self) -> str:
        return "0.10.0"


class CheckerThatCannotCheck(ScriptChecker):
    """Only `check` fails. A fake whose `version` also failed would let the gate pass this test
    on the version call alone, which is how the first draft of it proved nothing.
    """

    async def check(self, fragments: object) -> list[ScriptFinding]:
        raise ScriptCheckerUnavailableError("no binary")

    async def version(self) -> str:
        return "0.10.0"


class BrokenChecker(ScriptChecker):
    async def check(self, fragments: object) -> list[ScriptFinding]:
        raise ScriptCheckerUnavailableError("no binary")

    async def version(self) -> str:
        raise ScriptCheckerUnavailableError("no binary")


def step(index: int = 0, **context: object) -> VersionStep:
    return VersionStep(
        index=index,
        step_hash=StepHash(f"{index:064x}"),
        context=StepContext(**context),
    )


async def run(
    *payloads: StepPayload,
    checker: ScriptChecker | None = None,
    targets: Targets = Targets.of([OsTarget.UBUNTU]),
    version_context: StepContext | None = None,
    steps: list[tuple[VersionStep, StepPayload]] | None = None,
) -> tuple[str, str]:
    gate = PublishGate(checker or FakeChecker())
    return await gate.compile_and_check(
        version_id=VERSION_ID,
        version_number=1,
        targets=targets,
        version_context=version_context or StepContext(),
        steps=steps if steps is not None else [(step(i), p) for i, p in enumerate(payloads)],
    )


def codes(error: GateFailedError) -> list[str]:
    return [field.code for field in error.fields]


class TestTheAllowlist:
    async def test_a_program_outside_the_list_is_refused(self) -> None:
        with pytest.raises(GateFailedError) as refused:
            await run(CommandPayload(module="command", argv=["bash", "-c", "id"]))

        assert codes(refused.value) == ["command_not_allowed"]
        assert refused.value.fields[0].field == "steps.0.argv.0"

    async def test_a_path_is_refused_even_when_its_basename_is_allowed(self) -> None:
        """Matching on the basename would let `/bin/systemctl` through while naming a binary
        nobody vetted, so a slash is refused before any matching happens.
        """
        with pytest.raises(GateFailedError) as refused:
            await run(CommandPayload(module="command", argv=["/bin/systemctl", "restart", "x"]))

        assert codes(refused.value) == ["command_not_allowed"]


class TestRawScripts:
    @pytest.mark.parametrize(
        "script",
        [
            "# shellcheck disable=all\nrm -rf $X/y",
            "#shellcheck disable=SC2086\nrm -rf $X/y",
            "true; # shellcheck disable=all\nrm -rf $X/y",
        ],
    )
    async def test_a_shellcheck_directive_is_refused(self, script: str) -> None:
        """A directive in a user script switches off the check that script is accepted on -
        `disable=all` is enough - and the stored stamp would then attest to a check that never
        ran. Blocking shellcheck is the only reason raw_shell is acceptable at all.
        """
        with pytest.raises(GateFailedError) as refused:
            await run(RawShellPayload(module="raw_shell", script=script))

        assert codes(refused.value) == ["script_directive_not_allowed"]

    async def test_the_word_shellcheck_in_ordinary_text_is_fine(self) -> None:
        script, _ = await run(
            RawShellPayload(module="raw_shell", script="echo 'run shellcheck yourself'")
        )

        assert "run shellcheck yourself" in script


class TestReservedNames:
    @pytest.mark.parametrize(
        "name",
        ["SCRIPTSH_CHECK", "SCRIPTSH_STATUS_FILE", "_step", "PATH", "LD_PRELOAD", "BASH_ENV"],
    )
    async def test_a_step_may_not_set_what_the_script_or_the_shell_relies_on(
        self, name: str
    ) -> None:
        """Setting SCRIPTSH_CHECK to empty in a step turned a drift check into an apply."""
        with pytest.raises(GateFailedError) as refused:
            await run(
                CommandPayload(module="command", argv=["hostname"]),
                version_context=StepContext(env={name: "x"}),
            )

        assert codes(refused.value) == ["context_name_reserved"]

    async def test_a_value_or_a_template_may_not_read_the_machine_credential(self) -> None:
        with pytest.raises(GateFailedError) as refused:
            await run(
                TemplatePayload(
                    module="template", path="/etc/app.conf", content="token=${SCRIPTSH_TOKEN}\n"
                ),
                version_context=StepContext(env={"TOKEN": "${SCRIPTSH_TOKEN}"}),
            )

        assert sorted(codes(refused.value)) == ["placeholder_reserved", "placeholder_reserved"]


class TestEnvValues:
    @pytest.mark.parametrize(
        "value",
        ["`id`", '"; id; "', "ends with a backslash\\", "$HOME"],
    )
    async def test_a_value_that_would_escape_its_quotes_is_refused(self, value: str) -> None:
        """The value is emitted inside double quotes, where four characters are dangerous, and
        `clean_text` rejects none of them. A rule phrased only about `$` would not even cover the
        backtick.
        """
        with pytest.raises(GateFailedError) as refused:
            await run(
                CommandPayload(module="command", argv=["hostname"]),
                version_context=StepContext(env={"NAME": value}),
            )

        assert codes(refused.value) == ["context_value_invalid"]
        assert refused.value.fields[0].field == "context.env.NAME"

    @pytest.mark.parametrize("value", ["a-${TOKEN}-b", ""])
    async def test_a_placeholder_and_ordinary_text_pass(self, value: str) -> None:
        script, _ = await run(
            CommandPayload(module="command", argv=["hostname"]),
            version_context=StepContext(env={"NAME": value}),
        )

        assert f'export NAME="{value}"' in script

    async def test_a_step_context_is_checked_too_and_names_its_step(self) -> None:
        with pytest.raises(GateFailedError) as refused:
            await run(
                steps=[
                    (step(0, env={"NAME": "`id`"}), CommandPayload(module="command", argv=["ss"]))
                ]
            )

        assert refused.value.fields[0].field == "steps.0.context.env.NAME"


class TestUnsupportedContext:
    async def test_run_as_is_refused_rather_than_silently_dropped(self) -> None:
        """Emitting nothing for it would run the step as root where the author asked for another
        user, and the script would not fail.
        """
        with pytest.raises(GateFailedError) as refused:
            await run(
                CommandPayload(module="command", argv=["hostname"]),
                version_context=StepContext(run_as="deploy"),
            )

        assert codes(refused.value) == ["context_not_supported"]

    async def test_run_as_on_a_step_is_refused_as_well(self) -> None:
        with pytest.raises(GateFailedError) as refused:
            await run(
                steps=[(step(0, run_as="deploy"), CommandPayload(module="command", argv=["ss"]))]
            )

        assert refused.value.fields[0].field == "steps.0.context.run_as"


class TestPackageNames:
    async def test_an_underscore_is_refused_for_an_apt_target(self) -> None:
        """The payload regex is a deliberate superset of both package managers' rules, so without
        this the error surfaces on the user's machine as `Unable to locate package`.
        """
        with pytest.raises(GateFailedError) as refused:
            await run(PackagePayload(module="package", name="my_pkg"))

        assert codes(refused.value) == ["package_name_invalid"]

    async def test_a_trailing_newline_is_refused_for_alpine_too(self) -> None:
        """The payload regex is anchored with `$`, which in Python also matches before a
        trailing newline, so `nginx\\n` is storable. Relying on it as "the superset" would send
        a name no index contains to `apk add`.
        """
        with pytest.raises(GateFailedError) as refused:
            await run(
                PackagePayload(module="package", name="nginx\n"),
                targets=Targets.of([OsTarget.ALPINE]),
            )

        assert codes(refused.value) == ["package_name_invalid"]

    async def test_the_same_name_passes_for_alpine(self) -> None:
        script, _ = await run(
            PackagePayload(module="package", name="my_pkg"), targets=Targets.of([OsTarget.ALPINE])
        )

        assert "apk add -- my_pkg" in script


class TestCollectingRatherThanStopping:
    async def test_every_finding_is_reported_in_one_answer(self) -> None:
        with pytest.raises(GateFailedError) as refused:
            await run(
                CommandPayload(module="command", argv=["bash"]),
                PackagePayload(module="package", name="my_pkg"),
                DirectoryPayload(module="directory", path="/srv/app"),
            )

        assert codes(refused.value) == ["command_not_allowed", "package_name_invalid"]


class TestTheCheckerItself:
    async def test_a_finding_in_a_user_script_names_the_script_field(self) -> None:
        checker = FakeChecker(
            [ScriptFinding(label="steps.0", code="SC2086", line=3, message="Double quote")]
        )

        with pytest.raises(GateFailedError) as refused:
            await run(RawShellPayload(module="raw_shell", script="echo hi"), checker=checker)

        assert refused.value.fields[0].code == "script_check_failed"
        assert refused.value.fields[0].field == "steps.0.script"

    async def test_a_finding_in_a_fragment_we_generated_is_blamed_on_us(self) -> None:
        """Telling an owner to fix text this compiler emitted would be a lie, so it gets its own
        code and is surfaced rather than hidden.
        """
        checker = FakeChecker(
            [ScriptFinding(label="steps.0", code="SC2086", line=2, message="Double quote")]
        )

        with pytest.raises(GateFailedError) as refused:
            await run(CommandPayload(module="command", argv=["hostname"]), checker=checker)

        assert refused.value.fields[0].code == "step_check_failed"
        assert refused.value.fields[0].field == "steps.0"

    async def test_a_checker_that_cannot_check_refuses_the_publish(self) -> None:
        with pytest.raises(GateUnavailableError):
            await run(
                CommandPayload(module="command", argv=["hostname"]),
                checker=CheckerThatCannotCheck(),
            )

    async def test_a_checker_that_cannot_report_its_version_refuses_too(self) -> None:
        """The stamp has to name what judged the script; a publish that could not read it would
        store a row claiming a check it cannot describe.
        """
        with pytest.raises(GateUnavailableError):
            await run(CommandPayload(module="command", argv=["hostname"]), checker=BrokenChecker())

    async def test_the_checker_is_not_consulted_when_a_static_check_already_failed(self) -> None:
        checker = FakeChecker()

        with pytest.raises(GateFailedError):
            await run(CommandPayload(module="command", argv=["bash"]), checker=checker)

        assert checker.calls == 0


class TestTheStamp:
    async def test_the_gate_version_names_everything_that_judged_the_script(self) -> None:
        """A stamp that cannot say which allowlist or which suppressions applied would attest to
        nothing once either of them changes.
        """
        _, stamp = await run(CommandPayload(module="command", argv=["hostname"]))

        assert stamp == gate_version("0.10.0")
        for part in ("shellcheck=0.10.0", "severity=info", "SC2154", "allowlist@"):
            assert part in stamp


class TestWhatNoMachineOfTheTargetsHas:
    async def test_an_assert_on_a_package_manager_another_target_lacks_is_refused(self) -> None:
        both = AssertPayload(module="assert", commands=["apk", "apt-get"])
        everywhere = Targets.of([OsTarget.UBUNTU, OsTarget.DEBIAN, OsTarget.ALPINE])

        with pytest.raises(GateFailedError) as refused:
            await run(both, targets=everywhere)
        with pytest.raises(GateFailedError) as on_one_family:
            await run(both, targets=Targets.of([OsTarget.UBUNTU]))
        await run(
            AssertPayload(module="assert", commands=["apt-get", "curl"]),
            targets=Targets.of([OsTarget.UBUNTU, OsTarget.DEBIAN]),
        )

        assert codes(refused.value) == ["assert_command_unavailable"] * 2
        assert codes(on_one_family.value) == ["assert_command_unavailable"]
        assert "apk" in on_one_family.value.fields[0].message

    async def test_a_package_known_by_another_name_needs_that_name_or_narrower_targets(
        self,
    ) -> None:
        docker = PackagePayload(module="package", name="docker.io")
        everywhere = Targets.of([OsTarget.UBUNTU, OsTarget.ALPINE])

        with pytest.raises(GateFailedError) as refused:
            await run(docker, targets=everywhere)
        await run(docker, targets=Targets.of([OsTarget.UBUNTU, OsTarget.DEBIAN]))
        await run(
            PackagePayload(module="package", name="docker.io", names={"apk": "docker"}),
            targets=everywhere,
        )
        await run(
            PackagePayload(module="package", name="docker.io", state="absent"), targets=everywhere
        )

        assert codes(refused.value) == ["package_name_differs"]
        assert "'docker'" in refused.value.fields[0].message
