"""Work scheduled after a response (`ANALYSIS_SPEC.md` V2).

Its own DI scope, its own session: the request's has closed by the time this runs. Every error is
logged and swallowed - nothing that runs here may affect a response already sent, and the sweep
(`python -m src.app.jobs analyze-pending`) repairs whatever this drops.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from dishka import Scope

from src.app.application.playbooks.use_cases.analyze_version import AnalyzeVersion
from src.app.core.logging.logger import get_logger
from src.app.domain.playbooks.value_objects.identifiers import VersionId

if TYPE_CHECKING:
    from uuid import UUID

    from fastapi import FastAPI

logger = get_logger(__name__)


async def analyze_later(app: FastAPI, version_id: UUID) -> None:
    try:
        async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
            analyze = await scope.get(AnalyzeVersion)
            await analyze.execute(VersionId(version_id))
    except Exception:
        logger.exception("Background analysis of %s failed", version_id)
