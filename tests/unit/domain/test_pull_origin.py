"""What the audit keeps about a pull, and when a machine token opens anything
(`MACHINES_SPEC.md` M3, M4, M13)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.origin import Origin, recorded_address
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.machine_tokens import MachineToken
from src.app.domain.workspaces.value_objects import WorkspaceId

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
TEAM = WorkspaceId(uuid.uuid4())
CHOSEN = PlaybookId(uuid.uuid4())
OTHER = PlaybookId(uuid.uuid4())


@pytest.mark.parametrize(
    ("address", "anonymous", "public", "kept"),
    [
        ("203.0.113.9", True, True, "203.0.113.0/24"),
        ("2001:db8:abcd:12::1", True, True, "2001:db8:abcd::/48"),
        ("203.0.113.9", True, False, "203.0.113.9"),
        ("203.0.113.9", False, True, "203.0.113.9"),
        (None, True, True, None),
    ],
)
def test_only_a_stranger_on_a_public_playbook_is_reduced_to_a_network(
    address: str | None, anonymous: bool, public: bool, kept: str | None
) -> None:
    assert recorded_address(address, anonymous=anonymous, public=public) == kept


def test_the_identity_is_the_token_that_granted_the_pull_not_the_address() -> None:
    """Two pulls by one machine from two addresses are one machine; a member's two tokens on
    two servers are two."""
    assert Origin.machine("203.0.113.9", 7).key == Origin.machine("198.51.100.1", 7).key
    assert Origin.member(None, UserId(1), 3).key != Origin.member(None, UserId(1), 4).key
    assert Origin.anonymous(None, public=True).key == "ip:unknown"


def _token(**changes: object) -> MachineToken:
    fields: dict[str, object] = {
        "workspace_id": TEAM,
        "name": "web",
        "prefix": "ssmt_abcdefg",
        "token_hash": "0" * 64,
        "all_playbooks": False,
        "playbook_ids": frozenset({CHOSEN}),
    }
    fields.update(changes)
    return MachineToken(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("token", "workspace", "playbook", "opens"),
    [
        (_token(), TEAM, CHOSEN, True),
        (_token(), TEAM, OTHER, False),
        (_token(all_playbooks=True, playbook_ids=frozenset()), TEAM, OTHER, True),
        # M3: a scoped token whose playbooks are all gone opens nothing, not everything.
        (_token(playbook_ids=frozenset()), TEAM, CHOSEN, False),
        (_token(all_playbooks=True), WorkspaceId(uuid.uuid4()), CHOSEN, False),
        (_token(revoked_at=NOW - timedelta(seconds=1)), TEAM, CHOSEN, False),
        (_token(expires_at=NOW), TEAM, CHOSEN, False),
        (_token(expires_at=NOW + timedelta(seconds=1)), TEAM, CHOSEN, True),
    ],
)
def test_a_machine_token_opens_only_what_it_covers_while_live(
    token: MachineToken, workspace: WorkspaceId, playbook: PlaybookId, opens: bool
) -> None:
    assert token.opens(workspace, playbook, NOW) is opens
