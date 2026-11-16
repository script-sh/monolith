"""The compiler's output is the only artefact of this platform that runs as root on somebody
else's machine, so these assert the emitted text verbatim rather than its shape.
"""

from __future__ import annotations

import re
import uuid

import pytest

from src.app.domain.compiler import COMPILER_VERSION, compile_version
from src.app.domain.compiler._backends import DRIFT, UNCHECKED
from src.app.domain.compiler.script import subshell
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    CommandPayload,
    DirectoryPayload,
    PackagePayload,
    RawShellPayload,
    StepPayload,
)
from src.app.domain.steps.value_objects.step_hash import StepHash

VERSION_ID = VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555"))


def step(index: int, **context: object) -> VersionStep:
    return VersionStep(
        index=index,
        step_hash=StepHash(f"{index:064x}"),
        context=StepContext(**context),
    )


def compile_steps(
    *payloads: StepPayload,
    targets: Targets = Targets.of([OsTarget.UBUNTU]),
    version_context: StepContext | None = None,
) -> str:
    return compile_version(
        version_id=VERSION_ID,
        version_number=7,
        targets=targets,
        version_context=version_context or StepContext(),
        steps=[(step(index), payload) for index, payload in enumerate(payloads)],
    )


class TestTheEmittedForms:
    @pytest.mark.parametrize(
        ("os_target", "expected"),
        [
            (
                OsTarget.UBUNTU,
                "if ! dpkg-query -W -f='${db:Status-Status}' -- nginx 2>/dev/null"
                " | grep -qx installed; then"
                f" {DRIFT}; DEBIAN_FRONTEND=noninteractive apt-get install -y -- nginx; fi",
            ),
            (
                OsTarget.ALPINE,
                f"if ! apk info -e -- nginx | grep -q .; then {DRIFT}; apk add -- nginx; fi",
            ),
        ],
    )
    def test_installing_a_package_guards_on_the_installed_state(
        self, os_target: OsTarget, expected: str
    ) -> None:
        """`dpkg -s` is the wrong guard and is deliberately absent: it exits 0 for a package that
        was removed but not purged, so the install would be skipped for a package that is not
        installed and the step would report success having changed nothing.
        """
        body = subshell(
            PackagePayload(module="package", name="nginx"), StepContext(), Targets.of([os_target])
        )

        assert body == f"(\n  set -e\n  {expected}\n) </dev/null"
        assert "dpkg -s" not in body

    @pytest.mark.parametrize("os_target", [OsTarget.UBUNTU, OsTarget.ALPINE])
    def test_a_guard_is_an_if_and_never_a_trailing_and(self, os_target: OsTarget) -> None:
        """`guard && action` returns non-zero when the guard is false, which under `set -e` kills
        the run on the happy path - for `absent` on a package that is not installed, the most
        ordinary case there is.
        """
        body = subshell(
            PackagePayload(module="package", name="nginx", state="absent"),
            StepContext(),
            Targets.of([os_target]),
        )

        assert body.startswith("(\n  set -e\n  if ")
        assert "&&" not in body

    def test_a_directory_is_removed_with_rmdir_and_never_recursively(self) -> None:
        body = subshell(
            DirectoryPayload(module="directory", path="/srv/app", state="absent"),
            StepContext(),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert body == (
            f"(\n  set -e\n  if [ -d /srv/app ]; then {DRIFT}; rmdir -- /srv/app; fi\n) </dev/null"
        )
        assert "rm -rf" not in body

    def test_a_directory_carries_its_mode_and_owner(self) -> None:
        body = subshell(
            DirectoryPayload(module="directory", path="/srv/app", mode="0700", owner="deploy"),
            StepContext(),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert body == (
            "(\n  set -e\n"
            '  if ! { [ -d /srv/app ] && [ "$(stat -c %a /srv/app)" = 700 ]'
            ' && [ "$(stat -c %U /srv/app)" = deploy ]; };'
            f" then {DRIFT}; install -d -m 0700 -o deploy -- /srv/app; fi\n"
            ") </dev/null"
        )


class TestQuoting:
    def test_a_path_that_would_run_a_command_is_emitted_as_one_quoted_operand(self) -> None:
        """`absolute_path` permits this: it checks for a leading slash and no empty, `.` or `..`
        segment, and rejects nothing else. Quoting is what makes it inert, not the `--` guard.
        """
        body = subshell(
            DirectoryPayload(module="directory", path="/tmp/x;id"),
            StepContext(),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert "install -d -m 0755 -- '/tmp/x;id'" in body
        assert "[ -d '/tmp/x;id' ]" in body

    def test_every_argv_element_is_quoted(self) -> None:
        body = subshell(
            CommandPayload(module="command", argv=["systemctl", "restart", "a b;id"]),
            StepContext(),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert body == f"(\n  set -e\n  {UNCHECKED}\n  systemctl restart 'a b;id'\n) </dev/null"


class TestTheContextPrologue:
    def test_env_merges_by_key_while_cwd_is_replaced_whole(self) -> None:
        """`env` is a bag of independent facts and `cwd` is one fact. Merging scalars would mean a
        step could not move its working directory without restating everything else.
        """
        merged = subshell(
            CommandPayload(module="command", argv=["hostname"]),
            StepContext(cwd="/srv/step", env={"SHARED": "version", "STEP_ONLY": "yes"}),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert merged == (
            "(\n"
            "  set -e\n"
            f"  {UNCHECKED}\n"
            "  cd -- /srv/step\n"
            '  export SHARED="version"\n'
            '  export STEP_ONLY="yes"\n'
            "  hostname\n"
            ") </dev/null"
        )

    def test_the_merge_lets_a_step_override_one_key_and_keep_the_rest(self) -> None:
        script = compile_version(
            version_id=VERSION_ID,
            version_number=1,
            targets=Targets.of([OsTarget.UBUNTU]),
            version_context=StepContext(cwd="/srv/version", env={"A": "one", "B": "two"}),
            steps=[
                (
                    step(0, cwd="/srv/step", env={"B": "overridden"}),
                    CommandPayload(module="command", argv=["hostname"]),
                )
            ],
        )

        assert "cd -- /srv/step" in script
        assert 'export A="one"' in script
        assert 'export B="overridden"' in script
        assert "/srv/version" not in script

    def test_env_keys_are_sorted_so_the_output_cannot_depend_on_mapping_order(self) -> None:
        """Determinism cannot be pinned by compiling twice in one process, where iteration order
        is stable. Supplying the keys in reverse order is what makes the sort observable.
        """
        body = subshell(
            CommandPayload(module="command", argv=["hostname"]),
            StepContext(env={"ZULU": "z", "ALPHA": "a"}),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert body.index('export ALPHA="a"') < body.index('export ZULU="z"')

    def test_umask_precedes_cd_which_precedes_the_exports(self) -> None:
        body = subshell(
            CommandPayload(module="command", argv=["hostname"]),
            StepContext(umask="022", cwd="/srv", env={"A": "one"}),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert body == (
            f'(\n  set -e\n  {UNCHECKED}\n  umask 022\n  cd -- /srv\n  export A="one"\n  hostname\n'
            ") </dev/null"
        )


class TestAssembly:
    def test_the_header_carries_no_generation_time(self) -> None:
        """A clock in the header would make the output a function of when it was built, and the
        stored script would stop being reproducible from the version alone.
        """
        script = compile_steps(CommandPayload(module="command", argv=["hostname"]))

        header = script.split("\n(\n", 1)[0]
        assert script.startswith("#!/usr/bin/env bash\nset -euo pipefail\n")
        assert f"# version id: {VERSION_ID}" in header
        assert f"# compiler:   v{COMPILER_VERSION}" in header
        assert not re.search(r"\b20\d\d\b", header)

    def test_compiling_the_same_version_twice_gives_identical_bytes(self) -> None:
        payloads: tuple[StepPayload, ...] = (
            PackagePayload(module="package", name="nginx"),
            RawShellPayload(module="raw_shell", script="echo one\necho two\n"),
        )

        assert compile_steps(*payloads) == compile_steps(*payloads)

    def test_one_subshell_per_step_in_index_order(self) -> None:
        script = compile_version(
            version_id=VERSION_ID,
            version_number=1,
            targets=Targets.of([OsTarget.UBUNTU]),
            version_context=StepContext(),
            steps=[
                (step(1), CommandPayload(module="command", argv=["hostname"])),
                (step(0), CommandPayload(module="command", argv=["ldconfig"])),
            ],
        )

        assert script.count("\n(\n") == 2
        assert script.index("ldconfig") < script.index("hostname")

    def test_a_raw_shell_body_is_emitted_byte_for_byte(self) -> None:
        """Indenting it would rewrite the contents of any multi-line string literal, and would
        move a heredoc terminator off column zero, which makes the script unparseable and
        reports the owner's valid input as a defect in our compiler.
        """
        script = compile_steps(
            RawShellPayload(module="raw_shell", script='for f in a b; do\n  echo "$f"\ndone')
        )

        assert (
            f'(\n  set -e\n  {UNCHECKED}\nfor f in a b; do\n  echo "$f"\ndone\n) </dev/null'
            in script
        )

    def test_a_heredoc_survives_compilation(self) -> None:
        script = compile_steps(
            RawShellPayload(module="raw_shell", script="cat <<EOF > /etc/motd\nhello\nEOF")
        )

        assert "\ncat <<EOF > /etc/motd\nhello\nEOF\n) </dev/null" in script

    def test_each_step_is_given_an_empty_stdin(self) -> None:
        """The script arrives on the shell's stdin under `curl … | bash`. A step that reads it
        - `cat`, a prompt, anything interactive - swallows the steps that follow, and the run
        exits 0 having applied half of what was asked for.
        """
        script = compile_steps(
            CommandPayload(module="command", argv=["hostname"]),
            CommandPayload(module="command", argv=["ldconfig"]),
        )

        assert script.count(") </dev/null") == 2

    @pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x0b", "\x0c"])
    def test_an_exotic_line_separator_stays_inside_its_quotes(self, separator: str) -> None:
        """`str.splitlines()` treats these as newlines and bash does not. Splitting on one
        would emit a single quoted operand as two indented lines, so the step would act on a
        different path than the one stored - and the control-character check would never see
        the character, because by then it would be gone.
        """
        body = subshell(
            CommandPayload(module="command", argv=["systemctl", f"a{separator}b"]),
            StepContext(),
            Targets.of([OsTarget.UBUNTU]),
        )

        assert body.count("\n") == 4
        assert separator in body


class TestTheIndexRefresh:
    def test_a_version_with_no_package_step_does_not_refresh_the_index(self) -> None:
        script = compile_steps(CommandPayload(module="command", argv=["hostname"]))

        assert "apt-get update" not in script

    def test_three_package_steps_refresh_the_index_once_above_every_subshell(self) -> None:
        script = compile_steps(
            PackagePayload(module="package", name="nginx"),
            PackagePayload(module="package", name="curl"),
            PackagePayload(module="package", name="git"),
        )

        assert script.count("apt-get update") == 1
        assert script.index("apt-get update") < script.index("(\n")

    def test_the_refresh_does_not_abort_the_run_when_a_mirror_is_down(self) -> None:
        """Under `set -e` an unguarded `apt-get update` would kill a run that could have
        succeeded from cache; the install that follows fails loudly if the package really is
        missing.
        """
        script = compile_steps(PackagePayload(module="package", name="nginx"))

        assert "apt-get update || echo" in script

    def test_alpine_never_refreshes_because_apk_add_fetches_its_own_index(self) -> None:
        script = compile_steps(
            PackagePayload(module="package", name="nginx"), targets=Targets.of([OsTarget.ALPINE])
        )

        assert "update" not in script


class TestRunningAsRoot:
    def test_a_script_that_needs_root_says_so_before_the_index_refresh_and_any_step(self) -> None:
        script = compile_steps(PackagePayload(module="package", name="nginx"))

        check = script.index('[ "$(id -u)" -ne 0 ]')

        assert check < script.index("apt-get update")
        assert check < script.index('"package nginx" >&2')
        assert '[ -z "${SCRIPTSH_CHECK:-}" ] && [ "$(id -u)" -ne 0 ]' in script

    def test_a_script_that_only_writes_files_asks_for_no_root(self) -> None:
        script = compile_steps(DirectoryPayload(module="directory", path="/tmp/site"))

        assert "id -u" not in script
