"""The two ids, and why they are different kinds of uuid.

Neither has a database default. PostgreSQL 17 has no v7 generator without an extension, and
the deferred foreign key between the two tables needs the version id to exist before the
version row does - the playbook row is inserted first, pointing at a row that is not there
yet. Mixing "sometimes the database assigns it" with "sometimes the application does" is
exactly how a `uuid | None` that can never occur leaks into mappers and response schemas.
"""

import uuid
from dataclasses import dataclass
from typing import Self

from src.app.domain.shared.value_object import ValueObject


@dataclass(frozen=True, slots=True)
class PlaybookId(ValueObject):
    """v7: internal, listed and swept by owner, so time-ordered values keep the index local."""

    value: uuid.UUID

    @classmethod
    def generate(cls) -> Self:
        return cls(uuid.uuid7())

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, slots=True)
class VersionId(ValueObject):
    """v4: this is the public pull URL, so it must not leak its creation time and must not
    sit predictably beside the ids issued around it."""

    value: uuid.UUID

    @classmethod
    def generate(cls) -> Self:
        return cls(uuid.uuid4())

    def __str__(self) -> str:
        return str(self.value)
