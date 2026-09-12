"""The modules table and the ModuleName enum must agree.

Without this, adding a member to the enum and forgetting the migration fails as a foreign-key
violation the first time somebody saves a step of that kind - at runtime, in production,
rather than in CI.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from src.app.domain.steps.value_objects.module_name import ModuleName

if TYPE_CHECKING:
    from sqlalchemy import Engine

pytestmark = pytest.mark.integration


def test_the_seeded_modules_are_exactly_the_enum(engine: Engine) -> None:
    with engine.connect() as connection:
        seeded = {row.name for row in connection.execute(text("SELECT name FROM modules"))}

    assert seeded == {member.value for member in ModuleName}
