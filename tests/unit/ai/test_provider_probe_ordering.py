"""A3 of ORGANIZATIONS_SPEC: a probe takes the workspace row lock before it touches the provider
row, and its limiter is keyed by the provider's scope, not by who asked."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.app.application.ai.catalog_task import RefreshCatalogTask
from src.app.application.ai.providers import TestProvider, spend_test
from src.app.application.common.policies.access_policy import Principal
from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeResult
from src.app.application.common.ports.rate_limiter import RateLimitDecision
from src.app.domain.ai.providers import ProviderKind, ProviderScope
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.organizations import OrganizationId
from src.app.domain.workspaces.value_objects import Role
from tests.ai_doubles import WORKSPACE
from tests.unit.ai.test_ai_adapters import BOX, provider


async def test_the_second_transaction_locks_the_workspace_before_any_provider_write() -> None:
    order = MagicMock()
    found = provider(ProviderKind.OPENAI)
    providers, workspaces, ledger = AsyncMock(), AsyncMock(), AsyncMock()
    providers.get.return_value = found
    probe, limiter = AsyncMock(), AsyncMock()
    probe.probe.return_value = ProbeResult(ProbeOutcome.OK, 1, "ok", None, None)
    limiter.consume.return_value = RateLimitDecision(allowed=True, retry_after_seconds=0)
    order.attach_mock(workspaces.lock, "lock_workspace")
    order.attach_mock(ledger.settle, "record_usage")
    order.attach_mock(providers.record_test, "record_test")
    use_case = TestProvider(
        providers, workspaces, AsyncMock(), AsyncMock(), BOX, probe, limiter, ledger
    )
    actor = Principal(UserId(1), WORKSPACE, {WORKSPACE: Role.ADMIN})

    await use_case.execute(actor, WORKSPACE, found.id, "gpt-test")

    assert [call[0] for call in order.mock_calls] == [
        "lock_workspace",
        "record_usage",
        "record_test",
    ]


async def test_the_probe_limit_is_keyed_by_the_providers_scope() -> None:
    limiter = AsyncMock()
    limiter.consume.return_value = RateLimitDecision(allowed=True, retry_after_seconds=0)
    organization = OrganizationId.generate()

    await spend_test(limiter, ProviderScope.of_workspace(WORKSPACE))
    await spend_test(limiter, ProviderScope.of_organization(organization))

    assert [call.args[0] for call in limiter.consume.await_args_list] == [
        f"ai:test:{WORKSPACE.value}",
        f"ai:test:org:{organization.value}",
    ]


def test_a_refresh_task_names_a_workspace_or_an_organisation_and_old_payloads_still_parse() -> None:
    old = RefreshCatalogTask.model_validate(
        {
            "provider_id": "11111111-1111-1111-1111-111111111111",
            "workspace_id": str(WORKSPACE.value),
        }
    )

    assert old.organization_id is None
    with pytest.raises(ValueError, match="not both"):
        RefreshCatalogTask(provider_id=old.provider_id)
