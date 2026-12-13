"""Organisations group teams under one wallet (`ORGANIZATIONS_SPEC.md`)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Self

from src.app.domain.shared.value_object import ValueObject


@dataclass(frozen=True, slots=True)
class OrganizationId(ValueObject):
    value: uuid.UUID

    @classmethod
    def generate(cls) -> Self:
        return cls(uuid.uuid4())

    def __str__(self) -> str:
        return str(self.value)
