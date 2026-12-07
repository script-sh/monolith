from dataclasses import replace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from src.app.application.capabilities.auto_apply import ApplyApprovedVersion, AutoApplyInput
from src.app.application.common.policies.access_policy import OperatorPrincipal, SessionGrant
from src.app.domain.assistant.access_mode import AccessMode
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.workspaces.value_objects import WorkspaceId


async def test_auto_requires_explicit_person_command_and_deduplicates_by_turn() -> None:
    rules = Mock(authorize=AsyncMock())
    tasks = Mock(enqueue=AsyncMock())
    tool = ApplyApprovedVersion(rules, tasks)
    request = AutoApplyInput(
        rule_id="nginx-staging", version_id=uuid4(), machine_ids=frozenset({uuid4()})
    )
    grant = SessionGrant(
        session_id=uuid4(),
        user_id=7,
        access_mode=AccessMode.AUTO,
        message_seq=15,
        person_text="Could you show me the nginx-staging rule?",
    )
    caller = OperatorPrincipal(
        uuid4(), WorkspaceId(uuid4()), uuid4(), RiskClass.PROPOSE, None, None, None, grant
    )

    with pytest.raises(OperatorRefusedError):
        await tool(caller, request)
    tasks.enqueue.assert_not_awaited()

    caller = replace(caller, session=replace(grant, person_text="/apply nginx-staging"))
    first = await tool(caller, request)
    second = await tool(caller, request)
    assert first.dispatch_id == second.dispatch_id
    assert {call.kwargs["dedupe_key"] for call in tasks.enqueue.await_args_list} == {
        str(first.dispatch_id)
    }
    rules.authorize.assert_awaited_with(caller.workspace_id, request, caller)
