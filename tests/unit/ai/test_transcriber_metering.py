from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx
from sqlalchemy import JSON, LargeBinary, Text

from src.app.application.ai.errors import (
    AllowanceSpentError,
    AllowanceUnavailableError,
    PersonLimitReachedError,
)
from src.app.application.common.ports.ai_allowance import AiAllowance, AllowanceHold
from src.app.application.common.ports.ai_ledger import Reservation
from src.app.application.common.ports.ai_models import Caller, ProviderError, Route, RouteSource
from src.app.application.common.ports.transcriber import Audio
from src.app.core.logging.logger import configure_logging
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.domain.assistant.audio import AudioContainer
from src.app.infrastructure.ai.balance import OpenRouterBalance
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.meter import CallMeter
from src.app.infrastructure.ai.model_clients import ModelClients, PlatformEndpoint
from src.app.infrastructure.ai.transcriber import OpenAiTranscriber
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import AiUsageModel
from tests.ai_doubles import WORKSPACE, RecordingLedger
from tests.unit.ai.test_ai_adapters import BOX, provider
from tests.unit.ai.test_ai_probe import PUBLIC, resolving
from tests.unit.application.fakes import FakeCache
from tests.webm_builder import FIXTURES

if TYPE_CHECKING:
    from collections.abc import Iterator

    from src.app.domain.ai.providers import Provider
    from src.app.domain.workspaces.value_objects import WorkspaceId

URL = f"https://{PUBLIC}/v1/audio/transcriptions"
PER_MINUTE = Decimal("0.006")
RESERVED = Decimal("0.006")
SENTENCE = "the launch codes are rosebud"
CLIP = (FIXTURES / "chrome_like_3s.webm").read_bytes()


def route_for(found: Provider) -> Route:
    return Route(
        source=RouteSource.WORKSPACE,
        workspace_id=WORKSPACE,
        purpose=Purpose.TRANSCRIBE,
        kind=found.kind,
        model="gpt-4o-mini-transcribe",
        max_output_tokens=4096,
        identity="x",
        provider_id=found.id,
        usd_per_minute=PER_MINUTE,
    )


def transcriber_for(
    found: Provider, ledger: RecordingLedger, *, address: str = PUBLIC
) -> OpenAiTranscriber:
    transport = Transport(
        allow_private=False, resolver=resolving(address), is_public=lambda seen: seen == PUBLIC
    )

    async def lookup(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> Provider | None:
        return found

    clients = ModelClients(
        lookup,
        BOX,
        transport,
        None,
        ledger,
        OpenRouterBalance(FakeCache(), transport),
        timeout_seconds=5,
    )
    return OpenAiTranscriber(clients, ledger, None, timeout_seconds=5)


def compatible() -> Provider:
    return provider(ProviderKind.OPENAI_COMPATIBLE, base_url=f"https://{PUBLIC}/v1")


def ledger_with_room() -> RecordingLedger:
    return RecordingLedger(Reservation(uuid.uuid4(), RESERVED))


async def dictate(
    found: Provider, ledger: RecordingLedger, milliseconds: int = 60_000, **options: Any
) -> Any:
    audio = Audio(CLIP, AudioContainer.WEBM, milliseconds)
    return await transcriber_for(found, ledger, **options).transcribe(
        route_for(found), Caller(user_id=7), audio
    )


@pytest.mark.parametrize(
    ("failure", "counted", "moved"),
    [
        (httpx.ConnectError("refused"), Decimal(0), ProviderFailure.PROVIDER_DOWN),
        (httpx.ReadTimeout("slow"), RESERVED, ProviderFailure.PROVIDER_DOWN),
    ],
)
@respx.mock(assert_all_mocked=True)
async def test_a_transcription_that_never_left_costs_nothing_and_one_that_may_have_costs_the_hold(
    respx_mock: respx.MockRouter, failure: Exception, counted: Decimal, moved: ProviderFailure
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    respx_mock.post(URL).mock(side_effect=failure)

    with pytest.raises(ProviderError):
        await dictate(found, ledger)

    entry, released = ledger.settled[0]
    assert ledger.reserved_amounts[0][2] == RESERVED
    assert (entry.cost_usd, entry.cost_estimated, entry.purpose) == (
        counted,
        counted != 0,
        "transcribe",
    )
    assert ledger.reservation is not None
    assert released == ledger.reservation.id
    assert ledger.failed == [(found.id, moved)]


@pytest.mark.parametrize(
    ("status", "moved"),
    [(401, ProviderFailure.INVALID_KEY), (404, None)],
)
@respx.mock(assert_all_mocked=True)
async def test_an_answered_refusal_settles_zero_and_only_a_key_refusal_moves_the_status(
    respx_mock: respx.MockRouter, status: int, moved: ProviderFailure | None
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    respx_mock.post(URL).respond(status, json={"error": {"message": "no"}})

    with pytest.raises(ProviderError) as refused:
        await dictate(found, ledger)

    entry, _ = ledger.settled[0]
    assert (entry.cost_usd, entry.cost_estimated) == (Decimal(0), False)
    assert ledger.failed == ([] if moved is None else [(found.id, moved)])
    assert refused.value.reason is (moved or ProviderFailure.PROVIDER_DOWN)


@respx.mock(assert_all_mocked=True)
async def test_a_longer_duration_reported_by_the_provider_is_what_is_billed_and_returned(
    respx_mock: respx.MockRouter,
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    respx_mock.post(URL).respond(
        json={"text": SENTENCE, "usage": {"type": "duration", "seconds": 130}}
    )

    done = await dictate(found, ledger)

    entry, _ = ledger.settled[0]
    assert done.billed_ms == 130_000
    assert (entry.audio_ms, entry.cost_usd, entry.cost_estimated) == (
        130_000,
        Decimal("0.013000"),
        False,
    )


@respx.mock(assert_all_mocked=True)
async def test_a_shorter_or_equal_reported_duration_never_lowers_the_measured_bill(
    respx_mock: respx.MockRouter,
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    respx_mock.post(URL).respond(json={"text": "x", "usage": {"type": "duration", "seconds": 1}})

    done = await dictate(found, ledger)

    assert (done.billed_ms, ledger.settled[0][0].audio_ms) == (60_000, 60_000)


@respx.mock(assert_all_mocked=True)
async def test_an_answer_in_tokens_bills_our_measurement_and_keeps_the_tokens(
    respx_mock: respx.MockRouter,
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    respx_mock.post(URL).respond(
        json={
            "text": "x",
            "usage": {
                "type": "tokens",
                "input_tokens": 900,
                "output_tokens": 20,
                "total_tokens": 920,
            },
        }
    )

    done = await dictate(found, ledger)

    entry, _ = ledger.settled[0]
    assert done.billed_ms == 60_000
    assert (entry.audio_ms, entry.input_tokens, entry.output_tokens, entry.cost_usd) == (
        60_000,
        900,
        20,
        Decimal("0.006000"),
    )


@respx.mock(assert_all_mocked=True)
async def test_a_success_without_text_is_a_provider_failure_that_still_costs_the_hold(
    respx_mock: respx.MockRouter,
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    respx_mock.post(URL).respond(json={"words": []})

    with pytest.raises(ProviderError):
        await dictate(found, ledger)

    assert (ledger.settled[0][0].cost_usd, ledger.settled[0][0].outcome) == (
        RESERVED,
        "provider_down",
    )


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_a_host_that_now_resolves_privately_is_never_sent_and_settles_zero(
    respx_mock: respx.MockRouter,
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    sent = respx_mock.post(URL).respond(json={"text": "x"})

    with pytest.raises(ProviderError):
        await dictate(found, ledger, address="10.0.0.1")

    assert sent.call_count == 0
    assert ledger.settled[0][0].cost_usd == Decimal(0)
    assert ledger.failed == [(found.id, ProviderFailure.PROVIDER_DOWN)]


@respx.mock(assert_all_mocked=True)
async def test_the_file_name_and_type_come_from_the_sniffed_container(
    respx_mock: respx.MockRouter,
) -> None:
    found = compatible()
    sent = respx_mock.post(URL).respond(json={"text": "x"})

    await dictate(found, ledger_with_room())

    body = sent.calls.last.request.content
    assert b'filename="dictation.webm"' in body
    assert b"Content-Type: audio/webm" in body
    assert sent.calls.last.request.headers["authorization"].startswith("Bearer ")


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_a_platform_route_to_a_paid_account_never_reaches_the_generation_endpoint(
    respx_mock: respx.MockRouter,
) -> None:
    generation = respx_mock.route(host=PUBLIC).respond(json={"text": "x"})
    ledger = RecordingLedger()
    transport = Transport(allow_private=False)

    async def nothing(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> None:
        return None

    clients = ModelClients(
        nothing,
        BOX,
        transport,
        PlatformEndpoint(f"https://{PUBLIC}/v1", "sk-generation-key"),
        ledger,
        OpenRouterBalance(FakeCache(), transport),
        timeout_seconds=5,
    )
    platform = Route(
        source=RouteSource.PLATFORM,
        workspace_id=WORKSPACE,
        purpose=Purpose.TRANSCRIBE,
        kind=ProviderKind.OPENAI,
        model="whisper-1",
        max_output_tokens=4096,
        identity="openai:whisper-1",
        usd_per_minute=PER_MINUTE,
    )
    audio = Audio(CLIP, AudioContainer.WEBM, 3000)

    with pytest.raises(ProviderError):
        await OpenAiTranscriber(clients, ledger, None, timeout_seconds=5).transcribe(
            platform, Caller(user_id=1), audio
        )

    assert generation.call_count == 0
    assert ledger.settled == []


class Allowance(AiAllowance):
    def __init__(self, limit: Decimal, *, down: bool = False) -> None:
        self._limit = limit
        self._down = down
        self.held: list[Decimal] = []

    @property
    def limit_usd(self) -> Decimal:
        return self._limit

    async def reserve(self, user_id: int, estimate_usd: Decimal) -> AllowanceHold:
        if self._down:
            raise AllowanceUnavailableError
        if estimate_usd > self._limit:
            raise AllowanceSpentError
        self.held.append(estimate_usd)
        return AllowanceHold("20261120", user_id, estimate_usd)

    async def reserve_person(
        self, workspace_id: uuid.UUID, user_id: int, estimate_usd: Decimal, limit_usd: Decimal
    ) -> AllowanceHold:
        if self._down:
            raise AllowanceUnavailableError
        if estimate_usd > limit_usd:
            raise PersonLimitReachedError
        self.held.append(estimate_usd)
        return AllowanceHold("20261120", user_id, estimate_usd, workspace_id)

    async def settle(self, hold: AllowanceHold, actual_usd: Decimal) -> None:
        return None

    async def spent(self, user_id: int) -> Decimal | None:
        return None

    async def spent_person(self, workspace_id: uuid.UUID, user_id: int) -> Decimal | None:
        return None


def paid_platform_route() -> Route:
    return Route(
        source=RouteSource.PLATFORM,
        workspace_id=WORKSPACE,
        purpose=Purpose.TRANSCRIBE,
        kind=ProviderKind.OPENAI,
        model="whisper-1",
        max_output_tokens=4096,
        identity="openai:whisper-1",
        usd_per_minute=PER_MINUTE,
    )


async def test_a_paid_platform_transcription_holds_the_allowance_and_refuses_one_micro_short() -> (
    None
):
    ledger = RecordingLedger()
    caller = Caller(user_id=3)
    enough = Allowance(RESERVED)
    short = Allowance(RESERVED - Decimal("0.000001"))
    down = Allowance(RESERVED, down=True)

    flight = await CallMeter(ledger, paid_platform_route(), caller, None, enough).open(
        None, RESERVED
    )
    with pytest.raises(AllowanceSpentError):
        await CallMeter(ledger, paid_platform_route(), caller, None, short).open(None, RESERVED)
    with pytest.raises(AllowanceUnavailableError):
        await CallMeter(ledger, paid_platform_route(), caller, None, down).open(None, RESERVED)

    assert enough.held == [RESERVED]
    assert flight.hold is not None
    assert ledger.reserved_amounts == []


@pytest.fixture
def pinned_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved = (root.level, list(root.handlers))
    names = ("openai", "httpx", "httpcore")
    levels = [logging.getLogger(name).level for name in names]
    yield
    root.setLevel(saved[0])
    root.handlers[:] = saved[1]
    for name, level in zip(names, levels, strict=True):
        logging.getLogger(name).setLevel(level)


class Collected(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@respx.mock(assert_all_mocked=True)
async def test_neither_audio_nor_transcript_reaches_any_log_even_with_a_debug_root(
    respx_mock: respx.MockRouter, pinned_logging: None
) -> None:
    found = compatible()
    configure_logging("DEBUG")
    collected = Collected()
    logging.getLogger().addHandler(collected)
    respx_mock.post(URL).respond(
        json={"text": SENTENCE, "usage": {"type": "duration", "seconds": 3}}
    )

    await dictate(found, ledger_with_room(), 3200)

    assert collected.records
    text = " ".join(f"{record.getMessage()} {record.__dict__}" for record in collected.records)
    windows = [CLIP[start : start + 16] for start in range(0, 4000)]
    assert SENTENCE not in text
    assert not any(repr(window) in text or window.decode("latin-1") in text for window in windows)
    from_openai = [record for record in collected.records if record.name.startswith("openai")]
    assert [record for record in from_openai if record.levelno < logging.INFO] == []
    assert not any(
        "files" in record.__dict__ or "files" in record.getMessage() for record in from_openai
    )


def test_no_usage_column_could_hold_audio_or_text() -> None:
    kinds = {type(column.type) for column in AiUsageModel.__table__.columns}

    assert not kinds & {LargeBinary, Text, JSON}


@respx.mock(assert_all_mocked=True)
async def test_openrouter_reports_seconds_without_a_type_and_its_larger_cost_is_billed(
    respx_mock: respx.MockRouter,
) -> None:
    found = compatible()
    ledger = ledger_with_room()
    respx_mock.post(URL).respond(json={"text": SENTENCE, "usage": {"seconds": 90, "cost": 0.5}})

    done = await dictate(found, ledger)

    entry, _ = ledger.settled[0]
    assert done.billed_ms == 90_000
    assert entry.cost_usd == Decimal("0.5")


@respx.mock(assert_all_mocked=True)
async def test_a_platform_openrouter_dictation_reaches_its_transcription_endpoint(
    respx_mock: respx.MockRouter,
) -> None:
    called = respx_mock.post(URL).respond(json={"text": SENTENCE, "usage": {"seconds": 3}})
    ledger = RecordingLedger()
    transport = Transport(
        allow_private=False, resolver=resolving(PUBLIC), is_public=lambda seen: seen == PUBLIC
    )

    async def nothing(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> None:
        return None

    clients = ModelClients(
        nothing,
        BOX,
        transport,
        PlatformEndpoint(f"https://{PUBLIC}/v1", "sk-generation-key"),
        ledger,
        OpenRouterBalance(FakeCache(), transport),
        timeout_seconds=5,
    )
    platform = Route(
        source=RouteSource.PLATFORM,
        workspace_id=WORKSPACE,
        purpose=Purpose.TRANSCRIBE,
        kind=ProviderKind.OPENROUTER,
        model="openai/whisper-large-v3",
        max_output_tokens=4096,
        identity="openai:openai/whisper-large-v3",
        usd_per_minute=PER_MINUTE,
    )
    allowance = Allowance(Decimal("1"))

    done = await OpenAiTranscriber(clients, ledger, allowance, timeout_seconds=5).transcribe(
        platform, Caller(user_id=1), Audio(CLIP, AudioContainer.WEBM, 3000)
    )

    assert (done.text, called.call_count) == (SENTENCE, 1)
    assert allowance.held == [Decimal("0.000300")]
