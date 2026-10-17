"""What is stored must re-derive what was hashed, through jsonb's own key reordering.

jsonb does not preserve the key order it was given - it stores object keys sorted by length
and then bytewise - so the invariant has to hold over the VALUE, not over the bytes. Nothing
else in the system would notice if it stopped holding: the hash simply stops matching, and
the unchanged-version check silently starts giving the wrong answer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.services.canonical_json import digest
from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.version_repository import (
    SqlAlchemyVersionRepository,
)
from tests.integration._playbook_factory import build, insert_user, package_step, read_payload

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

# Mixed key lengths on purpose: jsonb sorts shorter keys first regardless of content, so a
# map of same-length keys would round-trip in code-point order by accident and prove nothing.
ADVERSARIAL_ENV = {
    "Z": "1",
    "PATH_EXTRA": "/opt/bin",
    "AB": "2",
    "NODE_ENV": "production",
    "A_VERY_LONG_VARIABLE_NAME": "yes",
}


async def test_a_stored_payload_still_hashes_to_its_own_id(session: AsyncSession) -> None:
    step = package_step("nginx")
    await SqlAlchemyStepRepository(session).store_all([step])
    await session.commit()

    stored = await read_payload(session, step.hash_id.value)

    assert digest(stored) == step.hash_id


async def test_a_stored_version_still_fingerprints_as_it_was_minted(
    session: AsyncSession,
) -> None:
    """This is what the unchanged-version rule rests on. A false negative mints a duplicate
    version; a false positive refuses a legitimate save. Neither raises and neither logs."""
    user = await insert_user(session, "print@example.com", "printuser")
    step = package_step("nginx")
    playbook, version = build(
        user_id=user,
        steps=[step],
        context=StepContext(env=ADVERSARIAL_ENV, cwd="/opt/app"),
        step_contexts=[StepContext(env=ADVERSARIAL_ENV, run_as="deploy")],
    )
    await SqlAlchemyStepRepository(session).store_all([step])
    await SqlAlchemyPlaybookRepository(session).add(playbook, version)
    await session.commit()
    session.expunge_all()

    read_back = await SqlAlchemyVersionRepository(session).get_current(playbook.id)

    assert read_back is not None
    assert read_back.fingerprint == version.fingerprint


async def test_jsonb_really_does_reorder_the_keys(session: AsyncSession) -> None:
    """Proves the test above is exercising something. If jsonb preserved input order, the
    round trip would succeed for a reason that has nothing to do with canonicalisation."""
    stored = await session.scalar(
        # CAST rather than ::jsonb: text() reads a doubled colon as its own parameter syntax.
        text("SELECT CAST(:doc AS jsonb)"),
        {"doc": '{"A_VERY_LONG_VARIABLE_NAME":"yes","Z":"1","AB":"2"}'},
    )

    assert list(stored) != ["A_VERY_LONG_VARIABLE_NAME", "Z", "AB"]
