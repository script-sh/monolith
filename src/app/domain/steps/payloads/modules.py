"""The module payloads: the pure action, and nothing about where it runs.

No field here may be typed `float`. JSON has one number type, so a float field receiving 2
serialises as `2.0` while an int field serialises as `2` - two hashes for one value. A
schema-level test enforces it across every model rather than trusting review.

No optional field may default to an empty container either. `None` is dropped from the
canonical mapping while `[]` and `{}` are kept, so a field defaulting to `[]` and the same
field absent would be two hashes for one meaning.
"""

import re
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from src.app.domain.steps.payloads._strings import (
    absolute_path,
    clean_text,
    reject_control_characters,
    reject_unencodable,
)

_PACKAGE_NAME = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")
_PACKAGE_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,127}$")
_MODE = re.compile(r"^[0-7]{3,4}$")
_UNIX_NAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\$?$")

MAX_ARGV_ITEMS = 64
MAX_ARGUMENT_LENGTH = 4096
MAX_SCRIPT_LENGTH = 65536
MAX_CONTENT_LENGTH = 65536
MAX_LINE_LENGTH = 4096
MAX_GROUPS = 32

_SERVICE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SYSCTL_KEY = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_-]+)+$")
_ARCH = re.compile(r"^[a-z0-9_]{1,16}$")
_COMMAND_NAME = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
_CRON_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_CRON_FIELD = r"[0-9A-Za-z*/,-]+"
_CRON_SCHEDULE = re.compile(
    rf"^(?:{_CRON_FIELD}(?: {_CRON_FIELD}){{4}}|@(?:hourly|daily|weekly|monthly|yearly|annually))$"
)
MAX_CRON_COMMAND_LENGTH = 1024
_URL_FORBIDDEN = re.compile(r"[\s'\"\\`<>$]")


def _normalised_text(value: str, *, what: str) -> str:
    """CRLF and a lone CR become LF before anything is checked, in that order - the same rule as
    `raw_shell.script`, so one text has one spelling and therefore one hash."""
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    reject_unencodable(text, what=what)
    reject_control_characters(text, what=what, allowed="\n\t")
    return text


class _Payload(BaseModel):
    # str_strip_whitespace is deliberately NOT set: it would rewrite raw_shell.script, and on
    # that field a rewrite changes the hash.
    model_config = ConfigDict(extra="forbid", frozen=True)


class PackageNames(_Payload):
    """UNIVERSAL_SPEC U4: the name in one family when it is not `name`. An object with named
    fields, not a map: a map's JSON schema needs `propertyNames`, which Anthropic's structured
    outputs refuse, and every OpenRouter route to Claude with it."""

    apt: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    apk: Annotated[str, Field(min_length=1, max_length=128)] | None = None

    @field_validator("apt", "apk")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        if value is not None and not _PACKAGE_NAME.match(value):
            raise ValueError("A package name must start alphanumeric and use [a-z0-9+._-].")
        return value

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        if self.apt is None and self.apk is None:
            raise ValueError("names lists at least one family, or is left out.")
        return self

    def listed(self) -> list[str]:
        return [family for family in ("apt", "apk") if getattr(self, family) is not None]


class PackagePayload(_Payload):
    module: Literal["package"]
    name: Annotated[str, Field(min_length=1, max_length=128)]
    state: Literal["present", "absent", "latest", "purged"] = "present"
    version: str | None = None

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str | None) -> str | None:
        if value is not None and not _PACKAGE_VERSION.match(value):
            raise ValueError("A package version may use letters, digits and . + : ~ _ - only.")
        return value

    @model_validator(mode="after")
    def _version_needs_present(self) -> Self:
        if self.version is not None and self.state != "present":
            raise ValueError("A version pins an installed package: use it with state present.")
        return self

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        """A permissive superset of Debian's and Alpine's rules rather than either one: a
        steps row is global and OS-agnostic, and the same step may be reused under a
        different os_target. Per-OS naming belongs in the gate, which knows the target."""
        if not _PACKAGE_NAME.match(value):
            raise ValueError("A package name must start alphanumeric and use [a-z0-9+._-].")
        return value

    names: PackageNames | None = None

    @model_serializer(mode="wrap")
    def _without_absent_names(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """A package written before `names` existed reads back exactly as it was written: every
        draft and response that echoes a payload would otherwise grow `names: null`, and a family
        left out would echo as `null` too."""
        document: dict[str, Any] = handler(self)
        names = document.get("names")
        if isinstance(names, dict):
            names = {family: name for family, name in names.items() if name is not None}
        if names:
            document["names"] = names
        else:
            document.pop("names", None)
        if document.get("version") is None:
            document.pop("version", None)
        return document

    def name_for(self, family: str) -> str:
        if self.names is not None:
            named = getattr(self.names, family, None)
            if isinstance(named, str):
                return named
        return self.name


class DirectoryPayload(_Payload):
    module: Literal["directory"]
    path: str
    state: Literal["present", "absent"] = "present"
    # Materialised rather than left to the compiler: the payload is frozen and the compiler
    # is not, so a compiler-side default means a compiler change silently alters the meaning
    # of an already-pinned version - a worse break than a changed hash.
    mode: Annotated[str, Field(pattern=_MODE.pattern)] = "0755"
    owner: Annotated[str | None, Field(max_length=32, pattern=_UNIX_NAME.pattern)] = None

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return absolute_path(value, what="A directory path")


class CommandPayload(_Payload):
    module: Literal["command"]
    argv: Annotated[list[str], Field(min_length=1, max_length=MAX_ARGV_ITEMS)]

    @field_validator("argv")
    @classmethod
    def _check_argv(cls, value: list[str]) -> list[str]:
        """The binary allowlist is the Phase 2 gate's job; this is shape only. Arguments
        after the first may be empty - `foo ""` is a legitimate invocation, and quoting is
        the compiler's responsibility. No shell interpolation is ever performed on argv."""
        for argument in value:
            if len(argument) > MAX_ARGUMENT_LENGTH:
                raise ValueError(f"An argument may not exceed {MAX_ARGUMENT_LENGTH} characters.")
            reject_unencodable(argument, what="An argument")
        if not value[0]:
            raise ValueError("The first element of argv must name a program.")
        if "\n" in value[0]:
            raise ValueError("The first element of argv may not contain a newline.")
        return value


class RawShellPayload(_Payload):
    module: Literal["raw_shell"]
    # A core-schema constraint, not a validator: it is applied before every mode="after"
    # validator, so it measures the string AS SUBMITTED, in characters. That is neither the
    # 64 KiB byte limit nor a tighter version of it - for non-ASCII input it is looser by up
    # to 4x, and the binding check is the byte size of the canonical payload. A CRLF script
    # is also refused early by up to its line count, because the rewrite below has not run
    # yet. Both are accepted: the direction is conservative, and moving the bound after the
    # rewrite would give up failing fast and reopen the ordering question below.
    script: Annotated[str, Field(max_length=MAX_SCRIPT_LENGTH)]

    @model_validator(mode="after")
    def _normalise_and_check_script(self) -> Self:
        """ONE validator, not three, because the order of these three steps is load-bearing
        and a function body states it unambiguously. Pydantic does run mode="after"
        validators in declaration order, but no test here pins that convention, and this is
        the one unit where being wrong is unrecoverable: splitting these apart and reordering
        them produces different stored bytes for the same script, which fragments dedup
        permanently once rows exist.

        Within the body the order matters just as much. \\r\\n must be rewritten before a
        lone \\r, or every CRLF becomes two newlines and the hash of every Windows-authored
        script changes with no error raised anywhere.
        """
        script = self.script.replace("\r\n", "\n").replace("\r", "\n")

        # After the rewrite, so \r is accepted as input and never survives as output.
        reject_unencodable(script, what="A script")
        reject_control_characters(script, what="A script", allowed="\n\t")

        # A check, never a rewrite: the stored script keeps its leading and trailing
        # whitespace, because indentation inside a heredoc or a continuation is meaningful
        # and stripping it would change the bytes and therefore the hash.
        if not script.strip():
            raise ValueError("A script may not be empty or only whitespace.")

        if script != self.script:
            object.__setattr__(self, "script", script)
        return self


class FilePayload(_Payload):
    """`content` is literal: `${NAME}` is written as those characters, never expanded
    (`MODULES_SPEC.md` M1). Expanding would make the written bytes differ from the stored ones
    and route secrets into files through a path nobody reviewed."""

    module: Literal["file"]
    path: str
    content: Annotated[str, Field(max_length=MAX_CONTENT_LENGTH)] = ""
    state: Literal["present", "absent"] = "present"
    mode: Annotated[str, Field(pattern=_MODE.pattern)] = "0644"
    owner: Annotated[str | None, Field(max_length=32, pattern=_UNIX_NAME.pattern)] = None

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return absolute_path(value, what="A file path")

    @field_validator("content")
    @classmethod
    def _check_content(cls, value: str) -> str:
        return _normalised_text(value, what="File content")


class LineInFilePayload(_Payload):
    module: Literal["line_in_file"]
    path: str
    line: Annotated[str, Field(min_length=1, max_length=MAX_LINE_LENGTH)]
    state: Literal["present", "absent"] = "present"

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return absolute_path(value, what="A file path")

    @field_validator("line")
    @classmethod
    def _check_line(cls, value: str) -> str:
        """One line: a newline would make "the line is present" mean two things at once, and
        `grep -x` could never find it."""
        reject_unencodable(value, what="A line")
        return reject_control_characters(value, what="A line", allowed="\t")


class ServicePayload(_Payload):
    module: Literal["service"]
    name: str
    state: Literal["started", "stopped", "restarted", "reloaded"] | None = None
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        """Alphanumeric first, so a name can never be read as an option - OpenRC's tools take
        no `--` (`MODULES_SPEC.md` M7)."""
        if not _SERVICE_NAME.match(value) or value.endswith("\n"):
            raise ValueError(
                "A service name must start with a letter or digit and use [A-Za-z0-9@._:-]."
            )
        return value

    @model_validator(mode="after")
    def _says_something(self) -> Self:
        if self.state is None and self.enabled is None:
            raise ValueError("A service step needs a state, an enabled flag, or both.")
        return self


class UserPayload(_Payload):
    module: Literal["user"]
    name: Annotated[str, Field(max_length=32, pattern=_UNIX_NAME.pattern)]
    state: Literal["present", "absent"] = "present"
    system: bool = False
    shell: str | None = None
    home: str | None = None
    groups: Annotated[list[str] | None, Field(max_length=MAX_GROUPS)] = None

    @field_validator("shell")
    @classmethod
    def _check_shell(cls, value: str | None) -> str | None:
        return None if value is None else absolute_path(value, what="A login shell")

    @field_validator("home")
    @classmethod
    def _check_home(cls, value: str | None) -> str | None:
        return None if value is None else absolute_path(value, what="A home directory")

    @field_validator("groups")
    @classmethod
    def _check_groups(cls, value: list[str] | None) -> list[str] | None:
        """A set, stored sorted and deduplicated (M8). Empty becomes None, for the same reason
        no optional field defaults to an empty container: absent and empty must hash alike."""
        if not value:
            return None
        for group in value:
            if not _UNIX_NAME.match(group) or group.endswith("\n"):
                raise ValueError(f"{group!r} is not a valid group name.")
        return sorted(set(value))


class DownloadPayload(_Payload):
    """`sha256` is required (M12): an unpinned fetch would make a pinned script's result depend
    on somebody else's server for as long as the link lives."""

    module: Literal["download"]
    url: Annotated[str, Field(min_length=9, max_length=2048)]
    path: str
    sha256: Annotated[str, Field(pattern=_SHA256.pattern)]
    mode: Annotated[str, Field(pattern=_MODE.pattern)] = "0644"
    owner: Annotated[str | None, Field(max_length=32, pattern=_UNIX_NAME.pattern)] = None

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        clean_text(value, what="A URL")
        if not value.startswith("https://"):
            raise ValueError("A download URL must use https://.")
        if _URL_FORBIDDEN.search(value):
            raise ValueError("A URL may not contain whitespace, quotes, backslashes, $ or <>.")
        return value

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return absolute_path(value, what="A file path")


class SysctlPayload(_Payload):
    module: Literal["sysctl"]
    key: Annotated[str, Field(max_length=128, pattern=_SYSCTL_KEY.pattern)]
    value: Annotated[str, Field(min_length=1, max_length=256)]

    @field_validator("key")
    @classmethod
    def _check_key(cls, value: str) -> str:
        if value.endswith("\n"):
            raise ValueError("A sysctl key may not end with a newline.")
        return value

    @field_validator("value")
    @classmethod
    def _check_value(cls, value: str) -> str:
        clean_text(value, what="A sysctl value")
        if value != value.strip():
            raise ValueError("A sysctl value may not start or end with whitespace.")
        return value


class GroupPayload(_Payload):
    module: Literal["group"]
    name: Annotated[str, Field(max_length=32, pattern=_UNIX_NAME.pattern)]
    state: Literal["present", "absent"] = "present"
    system: bool = False

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if value.endswith("\n"):
            raise ValueError("A group name may not end with a newline.")
        return value


class AssertPayload(_Payload):
    """Preconditions that stop the run with a named reason (`MODULES_SPEC.md` N1). The lists are
    sets, stored sorted, for the same one-spelling reason as `user.groups`."""

    module: Literal["assert"]
    arch: Annotated[list[str] | None, Field(max_length=8)] = None
    commands: Annotated[list[str] | None, Field(max_length=32)] = None
    min_free_mb: Annotated[int | None, Field(gt=0, le=10_000_000)] = None
    path: str = "/"
    min_memory_mb: Annotated[int | None, Field(gt=0, le=10_000_000)] = None

    @field_validator("arch")
    @classmethod
    def _check_arch(cls, value: list[str] | None) -> list[str] | None:
        return _name_set(value, _ARCH, what="an architecture")

    @field_validator("commands")
    @classmethod
    def _check_commands(cls, value: list[str] | None) -> list[str] | None:
        return _name_set(value, _COMMAND_NAME, what="a command name")

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return absolute_path(value, what="A path")

    @model_validator(mode="after")
    def _checks_something(self) -> Self:
        if (
            self.arch is None
            and self.commands is None
            and self.min_free_mb is None
            and self.min_memory_mb is None
        ):
            raise ValueError("An assert step needs at least one check.")
        return self


class CronPayload(_Payload):
    module: Literal["cron"]
    name: Annotated[str, Field(pattern=_CRON_NAME.pattern)]
    schedule: str
    command: Annotated[str, Field(min_length=1, max_length=MAX_CRON_COMMAND_LENGTH)]
    user: Annotated[str, Field(max_length=32, pattern=_UNIX_NAME.pattern)] = "root"
    state: Literal["present", "absent"] = "present"

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if value.endswith("\n"):
            raise ValueError("A cron name may not end with a newline.")
        return value

    @field_validator("schedule")
    @classmethod
    def _check_schedule(cls, value: str) -> str:
        """Five fields or one of the @-shortcuts the compiler can expand (N4). `@reboot` is not
        among them: BusyBox crond has no equivalent."""
        if not _CRON_SCHEDULE.match(value) or value.endswith("\n"):
            raise ValueError(
                "A schedule is five cron fields, or @hourly/@daily/@weekly/@monthly/@yearly."
            )
        return value

    @field_validator("command")
    @classmethod
    def _check_command(cls, value: str) -> str:
        return clean_text(value, what="A cron command")


class TemplatePayload(_Payload):
    """Like `file`, except that every `${NAME}` is expanded on the target from its environment,
    and nothing else is (N8). An unset one stops the run (N9)."""

    module: Literal["template"]
    path: str
    content: Annotated[str, Field(max_length=MAX_CONTENT_LENGTH)] = ""
    mode: Annotated[str, Field(pattern=_MODE.pattern)] = "0644"
    owner: Annotated[str | None, Field(max_length=32, pattern=_UNIX_NAME.pattern)] = None

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return absolute_path(value, what="A file path")

    @field_validator("content")
    @classmethod
    def _check_content(cls, value: str) -> str:
        return _normalised_text(value, what="Template content")


def _name_set(value: list[str] | None, rule: re.Pattern[str], *, what: str) -> list[str] | None:
    if not value:
        return None
    for item in value:
        if not rule.match(item) or item.endswith("\n"):
            raise ValueError(f"{item!r} is not {what}.")
    return sorted(set(value))


type StepPayload = Annotated[
    PackagePayload
    | DirectoryPayload
    | CommandPayload
    | RawShellPayload
    | FilePayload
    | LineInFilePayload
    | ServicePayload
    | UserPayload
    | DownloadPayload
    | SysctlPayload
    | GroupPayload
    | AssertPayload
    | CronPayload
    | TemplatePayload,
    Field(discriminator="module"),
]
