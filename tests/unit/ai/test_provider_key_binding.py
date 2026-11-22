"""W5: a provider's key is sealed for its kind and endpoint, so repointing the row does not
carry the key to the new address - the ciphertext refuses."""

from __future__ import annotations

import dataclasses

import pytest

from src.app.application.ai.providers import AiProvidersDisabledError, open_key
from src.app.domain.ai.providers import Provider, ProviderKind, bound_sealing_context
from tests.unit.ai.test_ai_adapters import BOX, KEY, provider

ENDPOINT = "https://llm.example.com/v1"


def sealed_for_endpoint() -> Provider:
    legacy = provider(ProviderKind.OPENAI_COMPATIBLE, base_url=ENDPOINT)
    sealed = BOX.seal(KEY.encode(), bound_sealing_context(legacy.id, legacy.kind, legacy.base_url))
    return dataclasses.replace(legacy, key_sealed=sealed)


def test_a_bound_key_opens_for_its_own_endpoint() -> None:
    assert open_key(BOX, sealed_for_endpoint()) == KEY


def test_a_bound_key_does_not_open_once_the_row_points_elsewhere() -> None:
    repointed = dataclasses.replace(
        sealed_for_endpoint(),
        base_url="https://attacker.example/v1",
    )

    with pytest.raises(AiProvidersDisabledError):
        open_key(BOX, repointed)


def test_a_key_sealed_before_the_binding_still_opens() -> None:
    legacy = provider(ProviderKind.OPENAI_COMPATIBLE, base_url=ENDPOINT)

    assert open_key(BOX, legacy) == KEY
