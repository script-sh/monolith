from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.ai.resolve import ResolveModel
from src.app.application.assistant.chats import (
    Allotment,
    ManageChats,
    OpenChat,
    PostMessage,
    ReadChat,
    StreamChat,
)
from src.app.application.assistant.choice import ChoiceCheck
from src.app.application.assistant.throttle import (
    DICTATION_LOCK_SECONDS,
    STREAM_SLOT_SLACK_SECONDS,
    AssistantThrottle,
    DictationLocks,
    DictationThrottle,
    StreamSlots,
)
from src.app.application.assistant.transcribe import TranscribeAudio
from src.app.application.common.ports.ai_allowance import AiAllowance
from src.app.application.common.ports.ai_models import AiRouting
from src.app.application.common.ports.assistant_keys import AssistantKeys, AssistantSealer
from src.app.application.common.ports.cache import Cache
from src.app.application.common.ports.event_bus import EventBus
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.core.config.settings import Settings
from src.app.domain.assistant.chat import ChatRepository
from src.app.domain.operators.operator import OperatorRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.infrastructure.ai.transcriber import FakeTranscriber, OpenAiTranscriber
from src.app.infrastructure.persistence.sqlalchemy.repositories.assistant_chats import (
    SqlAlchemyChatRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.assistant_keys import (
    SqlAlchemyAssistantKeys,
)
from src.app.infrastructure.security.assistant_sealer import AesAssistantSealer


class AssistantProvider(Provider):
    scope = Scope.REQUEST

    @provide
    def chats(self, session: AsyncSession) -> ChatRepository:
        return SqlAlchemyChatRepository(session)

    @provide
    def keys(self, session: AsyncSession) -> AssistantKeys:
        return SqlAlchemyAssistantKeys(session)

    @provide(scope=Scope.APP)
    def sealer(self, settings: Settings) -> AssistantSealer:
        key = settings.assistant_sealing.key
        return AesAssistantSealer(None if key is None else key.get_secret_value())

    @provide
    def throttle(self, limiter: RateLimiter, settings: Settings) -> AssistantThrottle:
        return AssistantThrottle(limiter, limit=settings.assistant.messages_per_minute)

    @provide
    def dictation_throttle(self, limiter: RateLimiter, settings: Settings) -> DictationThrottle:
        return DictationThrottle(limiter, limit=settings.assistant.dictations_per_minute)

    @provide
    def stream_slots(self, cache: Cache, settings: Settings) -> StreamSlots:
        return StreamSlots(
            cache,
            limit=settings.assistant.streams_per_person,
            ttl_seconds=int(settings.assistant.stream_seconds) + STREAM_SLOT_SLACK_SECONDS,
        )

    @provide
    def dictation_locks(self, cache: Cache) -> DictationLocks:
        return DictationLocks(cache, ttl_seconds=DICTATION_LOCK_SECONDS)

    @provide
    def transcribe_audio(
        self,
        operators: OperatorRepository,
        resolve: ResolveModel,
        throttle: DictationThrottle,
        allowance: AiAllowance,
        real: OpenAiTranscriber,
        offline: FakeTranscriber,
        unit_of_work: UnitOfWork,
        settings: Settings,
    ) -> TranscribeAudio:
        return TranscribeAudio(
            operators,
            resolve,
            throttle,
            allowance,
            real,
            offline,
            unit_of_work,
            enabled=settings.assistant.dictation,
        )

    @provide
    def open_chat(
        self,
        chats: ChatRepository,
        operators: OperatorRepository,
        activity: ActivityLog,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
        settings: Settings,
        keys: AssistantKeys,
        sealer: AssistantSealer,
        choices: ChoiceCheck,
    ) -> OpenChat:
        return OpenChat(
            chats,
            operators,
            activity,
            bus,
            throttle,
            unit_of_work,
            Allotment(settings.assistant.session_usd, settings.assistant.session_tokens),
            keys,
            sealer,
            choices,
        )

    @provide
    def choice_check(self, routing: AiRouting, resolve: ResolveModel) -> ChoiceCheck:
        return ChoiceCheck(routing, resolve)

    @provide
    def post_message(
        self,
        chats: ChatRepository,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
        choices: ChoiceCheck,
    ) -> PostMessage:
        return PostMessage(chats, bus, throttle, unit_of_work, choices)

    @provide
    def manage_chats(
        self,
        chats: ChatRepository,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
    ) -> ManageChats:
        return ManageChats(chats, bus, throttle, unit_of_work)

    @provide
    def read_chat(
        self,
        chats: ChatRepository,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
    ) -> ReadChat:
        return ReadChat(chats, bus, throttle, unit_of_work)

    @provide
    def stream_chat(
        self,
        chats: ChatRepository,
        bus: EventBus,
        throttle: AssistantThrottle,
        unit_of_work: UnitOfWork,
        slots: StreamSlots,
        settings: Settings,
    ) -> StreamChat:
        return StreamChat(
            chats,
            bus,
            throttle,
            unit_of_work,
            slots,
            stream_seconds=settings.assistant.stream_seconds,
        )
