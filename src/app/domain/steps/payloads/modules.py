"""The four module payloads: the pure action, and nothing about where it runs.

No field here may be typed `float`. JSON has one number type, so a float field receiving 2
serialises as `2.0` while an int field serialises as `2` - two hashes for one value. A
schema-level test enforces it across every model rather than trusting review.

No optional field may default to an empty container either. `None` is dropped from the
canonical mapping while `[]` and `{}` are kept, so a field defaulting to `[]` and the same
field absent would be two hashes for one meaning.
"""

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.app.domain.steps.payloads._strings import (
    absolute_path,
    reject_control_characters,
    reject_unencodable,
)

_PACKAGE_NAME = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")
_MODE = re.compile(r"^[0-7]{3,4}$")
_UNIX_NAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\$?$")

MAX_ARGV_ITEMS = 64
MAX_ARGUMENT_LENGTH = 4096
MAX_SCRIPT_LENGTH = 65536


class _Payload(BaseModel):
    # str_strip_whitespace is deliberately NOT set: it would rewrite raw_shell.script, and on
    # that field a rewrite changes the hash.
    model_config = ConfigDict(extra="forbid", frozen=True)


class PackagePayload(_Payload):
    module: Literal["package"]
    name: Annotated[str, Field(min_length=1, max_length=128)]
    state: Literal["present", "absent"] = "present"

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        """A permissive superset of Debian's and Alpine's rules rather than either one: a
        steps row is global and OS-agnostic, and the same step may be reused under a
        different os_target. Per-OS naming belongs in the gate, which knows the target."""
        if not _PACKAGE_NAME.match(value):
            raise ValueError("A package name must start alphanumeric and use [a-z0-9+._-].")
        return value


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


type StepPayload = Annotated[
    PackagePayload | DirectoryPayload | CommandPayload | RawShellPayload,
    Field(discriminator="module"),
]
