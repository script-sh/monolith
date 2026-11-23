from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.application.ai.errors import (
    AiProviderDownError,
    AiRateLimitedError,
    AllowanceSpentError,
    InsufficientFundsError,
    InvalidKeyError,
    PersonLimitReachedError,
)
from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.ai_models import Caller, ProviderError, RouteSource
from src.app.application.common.ports.transcriber import Audio
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure
from src.app.domain.assistant.audio import (
    AUDIO_TOLERANCE_MS,
    MAX_AUDIO_MS,
    MIN_AUDIO_MS,
    clean_transcript,
    container_of,
    measure,
)
from src.app.domain.assistant.errors import (
    AssistantDisabledError,
    AudioTooLongError,
    AudioTooShortError,
    TranscriptionUnavailableError,
)

if TYPE_CHECKING:
    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.assistant.throttle import DictationThrottle
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_allowance import AiAllowance
    from src.app.application.common.ports.ai_models import Route
    from src.app.application.common.ports.transcriber import Transcriber
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.operators.operator import OperatorRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = logging.getLogger(__name__)

HEAD_BYTES = 16


@dataclass(frozen=True, slots=True)
class DictationAdmission:
    workspace_id: WorkspaceId
    user_id: int
    route: Route


@dataclass(frozen=True, slots=True)
class Transcription:
    text: str
    seconds: int


def _translated(failure: ProviderError) -> Exception:
    if failure.reason is ProviderFailure.INSUFFICIENT_FUNDS:
        return InsufficientFundsError()
    if failure.reason is ProviderFailure.INVALID_KEY:
        return InvalidKeyError()
    if failure.reason is ProviderFailure.RATE_LIMITED:
        return AiRateLimitedError(failure.retry_after or 10)
    return AiProviderDownError()


class TranscribeAudio:
    def __init__(
        self,
        operators: OperatorRepository,
        resolve: ResolveModel,
        throttle: DictationThrottle,
        allowance: AiAllowance,
        transcriber: Transcriber,
        offline: Transcriber,
        unit_of_work: UnitOfWork,
        *,
        enabled: bool,
    ) -> None:
        self._operators = operators
        self._resolve = resolve
        self._throttle = throttle
        self._allowance = allowance
        self._transcriber = transcriber
        self._offline = offline
        self._unit_of_work = unit_of_work
        self._enabled = enabled

    async def admit(self, actor: Principal, workspace_id: WorkspaceId) -> DictationAdmission:
        try:
            return await self._admit(actor, workspace_id)
        finally:
            await self._unit_of_work.rollback()

    async def _admit(self, actor: Principal, workspace_id: WorkspaceId) -> DictationAdmission:
        if not self._enabled:
            raise TranscriptionUnavailableError
        assert_can(actor, workspace_id, Permission.VIEW)
        if await self._operators.assistant_off(workspace_id):
            raise AssistantDisabledError
        await self._throttle.check(actor.user_id.value)
        route = await self._resolve.resolve(workspace_id, Purpose.TRANSCRIBE, platform_allowed=True)
        if route is None:
            raise TranscriptionUnavailableError
        if route.source is RouteSource.PLATFORM and not route.offline:
            spent = await self._allowance.spent(actor.user_id.value)
            if spent is not None and spent >= self._allowance.limit_usd:
                raise AllowanceSpentError
        cap = route.person_daily_usd
        if route.source is RouteSource.WORKSPACE and cap is not None and cap > 0:
            used = await self._allowance.spent_person(workspace_id.value, actor.user_id.value)
            if used is not None and used >= cap:
                raise PersonLimitReachedError
        return DictationAdmission(workspace_id, actor.user_id.value, route)

    async def complete(
        self, admission: DictationAdmission, content_type: str, data: bytes
    ) -> Transcription:
        started = time.monotonic()
        container = container_of(content_type, data[:HEAD_BYTES])
        duration_ms = await asyncio.to_thread(measure, data, container)
        if duration_ms < MIN_AUDIO_MS:
            raise AudioTooShortError
        if duration_ms > MAX_AUDIO_MS + AUDIO_TOLERANCE_MS:
            raise AudioTooLongError
        route = admission.route
        transcriber = self._offline if route.offline else self._transcriber
        outcome = "ok"
        try:
            transcribed = await transcriber.transcribe(
                route, Caller(user_id=admission.user_id), Audio(data, container, duration_ms)
            )
        except ProviderError as failure:
            outcome = failure.reason.value
            raise _translated(failure) from None
        except Exception as error:
            outcome = getattr(error, "code", "failed")
            raise
        finally:
            if outcome != "ok":
                self._log(admission, container.value, len(data), duration_ms, outcome, started)
        billed_ms = transcribed.billed_ms
        self._log(admission, container.value, len(data), billed_ms, outcome, started)
        return Transcription(clean_transcript(transcribed.text), -(-billed_ms // 1000))

    @staticmethod
    def _log(
        admission: DictationAdmission,
        container: str,
        size: int,
        audio_ms: int,
        outcome: str,
        started: float,
    ) -> None:
        logger.info(
            "assistant_transcribed",
            extra={
                "workspace_id": str(admission.workspace_id.value),
                "user_id": admission.user_id,
                "source": admission.route.source.value,
                "container": container,
                "bytes": size,
                "audio_ms": audio_ms,
                "outcome": outcome,
                "latency_ms": int((time.monotonic() - started) * 1000),
            },
        )
