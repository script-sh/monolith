"""`OAUTH_SPEC.md` O9: whatever a provider calls somebody becomes a valid handle or nothing."""

from __future__ import annotations

import pytest

from src.app.domain.users.identities.identity import handle_from


@pytest.mark.parametrize(
    ("name", "handle"),
    [
        ("Octo.Cat", "octo-cat"),
        ("john__smith-", "john-smith"),
        ("Jürgen", "j-rgen"),
        ("x" * 80, "x" * 45),
        ("ab", None),
        ("12345", None),
        ("...", None),
        (None, None),
    ],
)
def test_a_provider_name_becomes_a_valid_handle_or_none(
    name: str | None, handle: str | None
) -> None:
    made = handle_from(name)

    assert (made.value if made else None) == handle
