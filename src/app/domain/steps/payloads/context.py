"""Where a step runs, which is deliberately not part of what the step IS.

Context is never hashed - baking cwd or env into a payload would fragment dedup, since
`npm install` in /a is the same action as in /b. It is stored on the assembly rows instead,
layered playbook-defaults under per-step override. The merge itself happens at compile time
and is not implemented here, so its shallow-versus-deep semantics stay changeable.
"""

import re
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.app.domain.steps.payloads._strings import absolute_path, clean_text

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UNIX_NAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\$?$")

MAX_ENV_ENTRIES = 64
MAX_ENV_VALUE_LENGTH = 4096


class StepContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cwd: str | None = None
    env: dict[str, str] | None = None
    run_as: Annotated[str | None, Field(pattern=_UNIX_NAME.pattern)] = None
    umask: Annotated[str | None, Field(pattern=r"^[0-7]{3,4}$")] = None

    @field_validator("cwd")
    @classmethod
    def _check_cwd(cls, value: str | None) -> str | None:
        return None if value is None else absolute_path(value, what="A working directory")

    @field_validator("env")
    @classmethod
    def _check_env(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        """An empty mapping normalises to None so that "no env" has exactly one spelling -
        the unchanged-version check compares canonical context, and two spellings of nothing
        would make an unchanged save look changed.

        Keys are POSIX variable names because they are emitted into an `export` in the
        compiled prologue: cheaper to refuse once here than to escape on every way out.
        Being ASCII, they are also NFC-invariant, which is what keeps the canonicaliser's
        post-normalisation key-collision guard unreachable for anything shipped today.
        """
        if not value:
            return None
        if len(value) > MAX_ENV_ENTRIES:
            raise ValueError(f"At most {MAX_ENV_ENTRIES} environment variables are allowed.")
        for name, entry in value.items():
            if not _ENV_NAME.match(name):
                raise ValueError(f"{name!r} is not a valid environment variable name.")
            if len(entry) > MAX_ENV_VALUE_LENGTH:
                raise ValueError(f"The value of {name!r} is too long.")
            clean_text(entry, what=f"The value of {name!r}")
        return value

    def to_json(self) -> dict[str, Any]:
        """Unset fields are dropped rather than written as nulls, so a context has exactly one
        spelling wherever it is stored or returned. The unchanged-version comparison
        canonicalises what it reads back, and two spellings of the same absence would make an
        unchanged save look like an edit."""
        return self.model_dump(mode="json", exclude_none=True)

    @classmethod
    def from_json(cls, raw: dict[str, Any] | None) -> Self:
        return cls.model_validate(raw or {})
