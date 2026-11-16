from __future__ import annotations

from typing import TYPE_CHECKING

from dishka import make_async_container

from src.app.core.config.settings import Settings
from src.app.core.di.ai_providers import AiProviderModule
from src.app.core.di.assistant_providers import AssistantProvider
from src.app.core.di.job_providers import JobProvider
from src.app.core.di.operator_providers import OperatorProvider
from src.app.core.di.providers import AppProvider, RequestProvider
from src.app.core.di.workspace_providers import WorkspaceProvider

if TYPE_CHECKING:
    from dishka import AsyncContainer


def make_container(settings: Settings) -> AsyncContainer:
    """Settings are a parameter, not a global, so tests can build a container against a
    throwaway database."""
    return make_async_container(
        AppProvider(),
        RequestProvider(),
        WorkspaceProvider(),
        JobProvider(),
        OperatorProvider(),
        AiProviderModule(),
        AssistantProvider(),
        context={Settings: settings},
    )
