"""Whatever turns a description into candidate steps (`GENERATION_SPEC.md` D8).

The answer is untrusted: `steps` is whatever the provider produced, and the use case validates
every item before anything else sees it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class GeneratorUnavailableError(Exception):
    """Timeout, transport failure, an error status or an answer that is not the envelope. The
    message is for the log only: a provider's error text can carry account details."""


class GeneratorDisabledError(Exception):
    """No provider is configured."""


@dataclass(frozen=True, slots=True)
class Finding:
    field: str
    message: str


@dataclass(frozen=True, slots=True)
class Turn:
    """One earlier message of a refining chat (`REFINE_CHAT_SPEC.md` C1). `role` is `user` or
    `assistant`."""

    role: str
    content: str


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    description: str
    targets: tuple[str, ...]
    # The draft being refined, as payload documents; empty when starting from nothing.
    current_steps: tuple[dict[str, Any], ...] = ()
    # What the previous attempt got wrong, empty on the first attempt.
    previous_steps: tuple[Any, ...] = ()
    feedback: tuple[Finding, ...] = ()
    # The chat so far, oldest first; empty for a one-off request.
    history: tuple[Turn, ...] = ()


@dataclass(frozen=True, slots=True)
class GeneratorAnswer:
    title: str = ""
    steps: tuple[Any, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)
    refusal: str | None = None


class StepGenerator(ABC):
    @property
    @abstractmethod
    def available(self) -> bool:
        """False only for the disabled adapter, so the UI can hide what cannot work."""

    @abstractmethod
    async def generate(self, request: GenerationRequest) -> GeneratorAnswer: ...
