"""The circular foreign key must be genuinely deferred, not merely declared so.

playbooks.current_version_id is NOT NULL and points at a version row that does not exist when
the playbook row is written. If the constraint were checked immediately, a playbook could
never be inserted at all; if it were dropped, a playbook could point at nothing forever.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration._playbook_factory import insert_user

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


async def test_a_playbook_whose_version_never_arrives_fails_at_commit(
    session: AsyncSession,
) -> None:
    """At COMMIT, not at the INSERT. A plain, undeferred foreign key would raise on the
    statement instead - which is what makes this test able to tell the two apart."""
    user = await insert_user(session, "dangling@example.com", "danglinguser")

    await session.execute(
        text(
            "INSERT INTO playbooks (id, workspace_id, user_id, title, os_target, targets, "
            "current_version_id) VALUES (:pb, (SELECT id FROM workspaces WHERE "
            "personal_owner_id = :user), :user, 'Orphan', 'ubuntu', '{ubuntu}', :ver)"
        ),
        {"pb": uuid4(), "user": user.value, "ver": uuid4()},
    )

    with pytest.raises(IntegrityError, match="fk_playbooks_current_version_id"):
        await session.commit()
